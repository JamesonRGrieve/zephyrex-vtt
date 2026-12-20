# SPDX-License-Identifier: AGPL-3.0-or-later
"""Moving into reach in a fight (Zephyrex RPG's scen184, 2026-12-12: "Fennick Quill attacks the
watchman with his shortsword" every round, the watchman out of reach, the fight stuck in round 2).
Against a real server under the srd-5e pack: a fighter with a longsword 35 feet from a Guard.
combat_options offers the Guard as an approach target of the longsword (not of the longbow, which
reaches already); take_combat_action with approach=true moves the fighter's token up to its Speed
(30 feet) and strikes; a target too far for that is a Dash toward it, no attack, the action spent."""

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
def field(server: TestClient) -> dict[str, Any]:
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Quay", user_id=gm.id, game_system_id=system_id)
    brann = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 12), ("proficiency-bonus", 2), ("longsword", None), ("longbow", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=brann["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    # A 100-pixel, 5-foot grid: Brann in the corner, the Guard seven squares off (35 feet).
    scene = _create(server, gm, "scene", name="Quayside", campaign_id=campaign["id"], width=4000, height=1000)
    token = _create(server, gm, "scene_token", name="Brann", scene_id=scene["id"], person_id=brann["id"], x=0, y=0)
    holt = _create(server, gm, "scene_token", name="Holt", scene_id=scene["id"], person_id=guard["id"], x=700, y=0)
    started = _run(
        RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], scene_id=scene["id"], person_ids=[brann["id"], guard["id"]])
    )
    assert started["status"] == "running", started
    return {"server": server, "gm": gm, "encounter": started["id"], "brann": brann, "guard": guard, "token": token, "holt": holt}


def _options(field: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(str(field["gm"].id), field["encounter"], field["brann"]["id"]))


def _token(field: dict[str, Any], key: str) -> dict[str, Any]:
    response = field["server"].get(f"/v1/scene_token/{field[key]['id']}", headers=_headers(field["gm"]))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()["scene_token"]
    return found


def _place(field: dict[str, Any], key: str, x: int) -> None:
    server, path = field["server"], f"/v1/scene_token/{field[key]['id']}"
    current = server.get(path, headers=_headers(field["gm"]))
    response = server.put(path, json={"scene_token": {"x": x}}, headers={**_headers(field["gm"]), "If-Match": current.headers["ETag"]})
    assert response.status_code == 200, response.text


def _brann_acts(field: dict[str, Any]) -> None:
    """Turns pass until it is Brann's, with his action free."""
    gm, encounter = str(field["gm"].id), field["encounter"]
    for _ in range(6):
        options = _options(field)
        if options["action_available"]:
            return
        _run(RPGCombatExtension.next_turn(gm, encounter))
    raise AssertionError("Brann's turn never came round")


def _approach(field: dict[str, Any]) -> dict[str, list[str]]:
    return {one["id"]: one["approach_targets"] for one in _options(field)["actions"]}


def test_a_melee_attack_offers_the_target_out_of_reach_as_an_approach(field: dict[str, Any]) -> None:
    guard = field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    options = _options(field)
    assert [(one["person_id"], one["distance_ft"]) for one in options["targets"]] == [(guard, 35)]
    offered = {one["id"]: (one["targets"], one["approach_targets"]) for one in options["actions"]}
    assert offered["attack:longsword"] == ([], [guard])
    assert offered["attack:unarmed-strike"] == ([], [guard])
    assert offered["attack:longbow"] == ([guard], []), "the longbow reaches already: nothing to approach"


def test_each_attack_states_its_outcomes_against_each_target_before_the_roll(field: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-12-13 (the operator: "the possible outcomes of every dice roll in the
    details"): against the Guard (AC 16 from its block), the longsword it must approach and the
    longbow that reaches, each with its total, its d20, its damage and the pack's natural 20 and 1."""
    guard = field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    said = {one["id"]: one["outcomes"] for one in _options(field)["actions"]}
    assert said["attack:longsword"] == {
        guard: {
            "target_ac": 16,
            "hit_at": "AC 16: a total of 16 or more hits (+5 to hit: a d20 of 11 or more)",
            "on_hit": "1d8+3 slashing damage",
            "on_crit": "A natural 20 hits whatever the total, and the damage dice roll 2 times: 2d8+3 slashing damage",
            "on_fumble": "A natural 1 misses whatever the total",
            "on_miss": "No damage",
            "save_dc": None,
        }
    }
    assert said["attack:longbow"][guard]["hit_at"] == "AC 16: a total of 16 or more hits (+4 to hit: a d20 of 12 or more)"
    assert said["attack:longbow"][guard]["on_hit"] == "1d8+2 piercing damage"


def test_approach_moves_up_to_its_speed_and_strikes(field: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, encounter, brann, guard = str(field["gm"].id), field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    _brann_acts(field)
    with pytest.raises(HTTPException) as reaction:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], use_reaction=True, approach=True))
    assert reaction.value.status_code == 422, "an approach is the combatant's own move, never a reaction"
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 15 if sides == 20 else 1)
    struck = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    # Six squares (30 feet, the SRD's Speed for a sheet without one) to the square beside the Guard.
    assert struck["moved"] == {"start": [0, 0], "end": [6, 0], "squares": 6, "feet": 30, "dashed": False, "distance_ft": 5, "reached": True, "stood_up": False, "opened": []}
    assert struck["name"] == "Longsword" and struck["roll"] == 15
    assert (_token(field, "token")["x"], _token(field, "token")["y"]) == (600, 0)
    assert _options(field)["action_available"] is False, "the attack spent the action"


def test_too_far_for_its_speed_it_dashes_toward_the_target(field: dict[str, Any]) -> None:
    gm, encounter, brann, guard = str(field["gm"].id), field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 2500)
    _brann_acts(field)
    assert _approach(field)["attack:longsword"] == [guard]
    dashed = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    # Twice its Speed (the Dash): twelve squares, still out of reach, so no attack.
    assert dashed["name"] == "Dash" and dashed["hit"] is False and dashed["damage"] == 0
    assert dashed["moved"] == {"start": [0, 0], "end": [12, 0], "squares": 12, "feet": 60, "dashed": True, "distance_ft": 65, "reached": False, "stood_up": False, "opened": []}
    assert _token(field, "token")["x"] == 1200
    assert _options(field)["action_available"] is False, "the Dash took the action"
    with pytest.raises(HTTPException) as again:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    assert again.value.status_code == 422


def test_a_thrown_weapon_can_close_in_and_strike_instead_of_throwing(field: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Zephyrex RPG's scen298, 2026-12-19: a Dagger "stab" at 25 feet was thrown at Disadvantage, its
    long range. A thrown melee weapon (here the Improvised Weapon, 1d4, thrown 20/60) lists such a target
    in both its targets and its approach_targets: approach=true closes in and strikes."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, encounter, brann, guard = str(field["gm"].id), field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 500)
    _brann_acts(field)
    offered = {one["id"]: one for one in _options(field)["actions"]}
    improvised = offered["attack:improvised-weapon"]
    assert (improvised["targets"], improvised["approach_targets"]) == ([guard], [guard])
    assert guard in improvised["disadvantage"], "the throw at 25 feet is beyond its normal range"
    assert offered["attack:longbow"]["approach_targets"] == [], "a weapon that can't strike in melee never closes in"
    assert offered["attack:longsword"]["approach_targets"] == [guard]
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 15 if sides == 20 else 1)
    struck = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:improvised-weapon", target_ids=[guard], approach=True))
    assert struck["moved"] == {"start": [0, 0], "end": [4, 0], "squares": 4, "feet": 20, "dashed": False, "distance_ft": 5, "reached": True, "stood_up": False, "opened": []}
    assert struck["name"] == "Improvised Weapon" and struck["roll"] == 15


def test_options_search_the_ground_once_and_read_the_trait_table_once_however_many_targets(
    server: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zephyrex RPG's probe198 (2026-12-13): combat_options took 3–11 s in a 13-combatant fight, from
    a pathfinding search per out-of-reach target (0.4–0.75 s each) and a full read of the system's
    trait table per sheet read (10–16 a call, 0.17 s each). Against four spread-out Guards, one call
    now searches once and reads the table once; and current_encounter carries each one's hit points,
    so a caller after them alone needn't ask for the options."""
    import sys

    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, player = create_user(server), create_user(server)
    system_id = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="The Lantern", user_id=gm.id, game_system_id=system_id)
    hero = _create(server, gm, "person", name="Fennick", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 14), ("dexterity", 14), ("hit-points", 12), ("proficiency-bonus", 2), ("longsword", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=hero["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    scene = _create(server, gm, "scene", name="Lantern Yard", campaign_id=campaign["id"], width=4000, height=4000)
    _create(server, gm, "scene_token", name="Fennick", scene_id=scene["id"], person_id=hero["id"], x=1000, y=1000)
    guards = []
    for index, (x, y) in enumerate(((1700, 1000), (1000, 1800), (300, 300), (1900, 1900))):
        guard = _create(server, gm, "person", name=f"Watch {index}", kind="npc", campaign_id=campaign["id"])
        _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
        _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
        _create(server, gm, "scene_token", name=guard["name"], scene_id=scene["id"], person_id=guard["id"], x=x, y=y)
        guards.append(guard["id"])
    started = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], scene_id=scene["id"], person_ids=[hero["id"], *guards]))

    searches, listings = [], []
    real_routes, real_list = BLL_RPGCombat.routes, BLL_RPGCombat.TraitManager.list

    def counted_routes(*args: Any, **kwargs: Any) -> Any:
        searches.append(1)
        return real_routes(*args, **kwargs)

    def counted_list(self: Any, *args: Any, **kwargs: Any) -> Any:
        if sys._getframe(1).f_code.co_filename.endswith("BLL_RPGCombat.py"):
            listings.append(kwargs)
        return real_list(self, *args, **kwargs)

    monkeypatch.setattr(BLL_RPGCombat, "routes", counted_routes)
    monkeypatch.setattr(BLL_RPGCombat.TraitManager, "list", counted_list)
    options = _run(RPGCombatExtension.combat_options(str(gm.id), started["id"], hero["id"]))
    sword = next(one for one in options["actions"] if one["id"] == "attack:longsword")
    assert set(sword["approach_targets"]) == set(guards), "every Guard is out of reach, and a move brings each closer"
    assert set(sword["outcomes"]) == set(guards)
    assert len(searches) == 1, f"one search for {len(guards)} targets, not {len(searches)}"
    # The operator, 2026-12-14 ("Fix the trait table problem"): no longer the whole table even once; each
    # read names its traits by id (a sheet's own), at most one per combatant whose sheet is read.
    assert listings and all(one.get("filters") for one in listings), listings
    assert len(listings) <= 1 + len(guards), f"{len(listings)} trait reads for {1 + len(guards)} combatants"

    current = _run(RPGCombatExtension.current_encounter(str(gm.id), campaign["id"]))
    shown = {one["person_id"]: (one["hp"], one["hp_max"]) for one in current["combatants"]}
    assert shown[hero["id"]] == (12, 12) and all(shown[guard][1] is not None for guard in guards)
    assert {target["person_id"]: target["hp"] for target in options["targets"]} == {guard: shown[guard][0] for guard in guards}


def test_a_shove_knocks_prone_or_pushes_and_a_grapple_grapples_on_a_failed_save(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zephyrex RPG's scen200 (2026-12-14): "knocks the half-orc's mate off his feet" had no action to
    resolve as, so a trip dealt a shortsword's damage. Unarmed Strike's Grapple and Shove (Rules
    Glossary): the target's Strength or Dexterity save, its better, against 8 + Strength modifier +
    Proficiency Bonus; on a failure Prone, a push 5 feet straight away, or Grappled; on a success,
    nothing. A grapple out of reach moves into reach first, as an attack does."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, player = create_user(server), create_user(server)
    g = str(gm.id)
    system_id = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(g))}["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="The Quay", user_id=gm.id, game_system_id=system_id)
    hero = _create(server, gm, "person", name="Fennick", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 14), ("dexterity", 14), ("hit-points", 12), ("proficiency-bonus", 2), ("longsword", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=hero["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    scene = _create(server, gm, "scene", name="Quay", campaign_id=campaign["id"], width=3000, height=3000)
    _create(server, gm, "scene_token", name="Fennick", scene_id=scene["id"], person_id=hero["id"], x=1000, y=1000)
    mate = _create(server, gm, "person", name="The half-orc's mate", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(g, mate["id"], "guard"))
    _create(server, gm, "disposition", person_id=mate["id"], target_kind="party", attitude="hostile", is_default=True)
    _create(server, gm, "scene_token", name=mate["name"], scene_id=scene["id"], person_id=mate["id"], x=1100, y=1000)
    started = _run(RPGCombatExtension.start_encounter(g, campaign["id"], scene_id=scene["id"], person_ids=[hero["id"], mate["id"]]))
    encounter = started["id"]

    def options() -> dict[str, Any]:
        return _run(RPGCombatExtension.combat_options(g, encounter, hero["id"]))

    def heros_turn() -> None:
        _run(RPGCombatExtension.next_turn(g, encounter))
        while not options()["turn"]:
            _run(RPGCombatExtension.next_turn(g, encounter))

    def conditions() -> list[str]:
        # Taking off a condition it doesn't have changes nothing, and returns the state.
        return list(_run(RPGCombatExtension.set_condition(g, mate["id"], "Blinded", False))["conditions"])

    offered = {one["id"]: one for one in options()["actions"] if one["kind"] == "unarmed"}
    assert list(offered) == ["unarmed:grapple", "unarmed:shove-prone", "unarmed:shove-push"]
    assert all(one["targets"] == [mate["id"]] for one in offered.values())
    told = offered["unarmed:shove-prone"]["outcomes"][mate["id"]]
    # Fennick: Strength 14 (+2) and Proficiency +2, DC 12; the Guard's better save: Strength 13 or Dexterity 12, +1.
    assert told["save_dc"] == 12 and told["target_ac"] is None
    assert told["hit_at"].startswith("DC 12 Strength saving throw, the target's better of Strength or Dexterity: it saves on a total of 12 or more (+1: a d20 of 11 or more)")
    assert told["on_hit"] == "On a failed save: the target has the Prone condition"

    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 1)
    if not options()["turn"]:
        heros_turn()
    trip = _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:shove-prone", target_ids=[mate["id"]]))
    assert (trip["saved"], trip["hit"], trip["condition"], trip["save_dc"], trip["damage"]) == (False, True, "Prone", 12, 0)
    assert trip["save_ability"] == "strength" and trip["total"] == 2
    assert "Prone" in conditions()
    shove = _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:shove-push", target_ids=[mate["id"]], use_reaction=True))
    assert (shove["saved"], shove["pushed_to"], shove["condition"]) == (False, [12, 10], None)
    assert {one["person_id"]: one["distance_ft"] for one in options()["targets"]}[mate["id"]] == 10, "pushed 5 feet straight away"

    # Next round: 10 feet off, the grapple moves Fennick into reach first, then grapples.
    heros_turn()
    assert mate["id"] in {one["id"]: one for one in options()["actions"]}["unarmed:grapple"]["approach_targets"]
    grab = _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:grapple", target_ids=[mate["id"]], approach=True))
    assert (grab["condition"], grab["moved"]["reached"]) == ("Grappled", True)
    assert {"Prone", "Grappled"} <= set(conditions())

    # A made save does nothing.
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 20)
    heros_turn()
    _run(RPGCombatExtension.set_condition(g, mate["id"], "Prone", False))
    held = _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:shove-prone", target_ids=[mate["id"]]))
    assert (held["saved"], held["hit"], held["condition"]) == (True, False, None)
    assert "Prone" not in conditions()


def test_prone_and_grappled_change_rolls_and_moves_and_a_grapple_can_be_escaped(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Phase 2 of Grapple and Shove (Rules Glossary › Prone, Grappled; Ending a Grapple): an attack
    roll against a Prone target within 5 feet has Advantage, and a Prone attacker has Disadvantage,
    the two cancelling; the grappled one's escape is its action, the better of Athletics and
    Acrobatics against the grappler's DC; a Prone mover stands first with half its Speed; the fight's
    end lets every grapple go."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, player = create_user(server), create_user(server)
    g = str(gm.id)
    system_id = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(g))}["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="The Quay", user_id=gm.id, game_system_id=system_id)
    hero = _create(server, gm, "person", name="Fennick", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 14), ("dexterity", 14), ("hit-points", 40), ("proficiency-bonus", 2), ("longsword", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=hero["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    scene = _create(server, gm, "scene", name="Quay", campaign_id=campaign["id"], width=3000, height=3000)
    _create(server, gm, "scene_token", name="Fennick", scene_id=scene["id"], person_id=hero["id"], x=1000, y=1000)
    mate = _create(server, gm, "person", name="The half-orc's mate", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(g, mate["id"], "guard"))
    _create(server, gm, "disposition", person_id=mate["id"], target_kind="party", attitude="hostile", is_default=True)
    _create(server, gm, "scene_token", name=mate["name"], scene_id=scene["id"], person_id=mate["id"], x=1100, y=1000)
    encounter = _run(RPGCombatExtension.start_encounter(g, campaign["id"], scene_id=scene["id"], person_ids=[hero["id"], mate["id"]]))["id"]

    def options(who: str) -> dict[str, Any]:
        return _run(RPGCombatExtension.combat_options(g, encounter, who))

    def turn_of(who: str) -> None:
        _run(RPGCombatExtension.next_turn(g, encounter))
        while not options(who)["turn"]:
            _run(RPGCombatExtension.next_turn(g, encounter))

    def conditions(who: str) -> list[str]:
        return list(_run(RPGCombatExtension.set_condition(g, who, "Blinded", False))["conditions"])

    def action(who: str, action_id: str) -> dict[str, Any]:
        return {one["id"]: one for one in options(who)["actions"]}[action_id]

    if not options(hero["id"])["turn"]:
        turn_of(hero["id"])
    # The mate Prone, 5 feet off: Fennick's longsword has Advantage.
    _run(RPGCombatExtension.set_condition(g, mate["id"], "Prone"))
    sword = action(hero["id"], "attack:longsword")
    assert sword["advantage"] == {mate["id"]: "the target is Prone, within 5 ft"} and sword["disadvantage"] == {}
    assert sword["outcomes"][mate["id"]]["hit_at"].endswith("; rolled with Advantage (the target is Prone, within 5 ft): 2 d20, the higher kept")
    # Fennick Prone too: Disadvantage, and the two cancel to one d20.
    _run(RPGCombatExtension.set_condition(g, hero["id"], "Prone"))
    sword = action(hero["id"], "attack:longsword")
    assert sword["advantage"] == {} and sword["disadvantage"] == {}
    assert sword["outcomes"][mate["id"]]["hit_at"].endswith(
        "; Advantage (the target is Prone, within 5 ft) and Disadvantage (the attacker is Prone) cancel: one d20"
    )
    _run(RPGCombatExtension.set_condition(g, hero["id"], "Prone", False))

    # Grappled: the mate's escape is offered against Fennick's DC 12, with its better check.
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 1)
    grab = _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:grapple", target_ids=[mate["id"]]))
    assert grab["condition"] == "Grappled"
    turn_of(mate["id"])
    escape = action(mate["id"], "unarmed:escape")
    assert (escape["kind"], escape["needs_target"], escape["targets"]) == ("unarmed", False, [hero["id"]])
    # The Guard: Strength 13 and Dexterity 12, both +1, no Athletics or Acrobatics; Athletics first on a tie.
    assert escape["outcomes"][hero["id"]]["hit_at"] == "DC 12 Athletics check: escapes on a total of 12 or more (+1: a d20 of 11 or more)"
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 20)
    out = _run(RPGCombatExtension.take_combat_action(g, encounter, mate["id"], "unarmed:escape"))
    assert (out["hit"], out["total"], out["save_dc"], out["ended_condition"], out["released"]) == (True, 21, 12, "Grappled", [mate["id"]])
    assert "Grappled" not in conditions(mate["id"]) and "unarmed:escape" not in {one["id"] for one in options(mate["id"])["actions"]}

    # Pushed 10 feet off while still Prone, the mate stands with half its Speed, then closes in.
    turn_of(hero["id"])
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 1)
    _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:shove-push", target_ids=[mate["id"]]))
    turn_of(mate["id"])
    assert hero["id"] in action(mate["id"], "attack:unarmed-strike")["approach_targets"]
    closed = _run(RPGCombatExtension.take_combat_action(g, encounter, mate["id"], "attack:unarmed-strike", target_ids=[hero["id"]], approach=True))
    assert (closed["moved"]["stood_up"], closed["moved"]["reached"], closed["moved"]["squares"]) == (True, True, 1)
    assert "Prone" not in conditions(mate["id"])

    # A grapple lasts only the fight.
    turn_of(hero["id"])
    _run(RPGCombatExtension.take_combat_action(g, encounter, hero["id"], "unarmed:grapple", target_ids=[mate["id"]]))
    assert "Grappled" in conditions(mate["id"])
    _run(RPGCombatExtension.end_encounter(g, encounter))
    assert "Grappled" not in conditions(mate["id"])


def test_an_approach_opens_a_closed_door_on_its_way_but_not_a_locked_one(field: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Zephyrex RPG's scen316, 2026-12-20: a fighter behind a shut door never reached the fight. The
    approach walks through a closed door, opening it (moved.opened); a locked door stays a wall."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    server, gm, encounter, brann, guard = field["server"], field["gm"], field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    door = _create(server, gm, "scene_wall", scene_id=field["token"]["scene_id"], points=[[400, 0], [400, 1000]], door_type="door", door_state="closed")
    path = f"/v1/scene_wall/{door['id']}"
    try:
        _brann_acts(field)
        assert _approach(field)["attack:longsword"] == [guard], "the closed door doesn't hide the way"
        monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 2)  # a miss: the Guard stays up for the rest
        struck = _run(RPGCombatExtension.take_combat_action(str(gm.id), encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
        assert (struck["moved"]["end"], struck["moved"]["reached"], struck["moved"]["opened"]) == ([6, 0], True, [door["id"]])
        assert server.get(path, headers=_headers(gm)).json()["scene_wall"]["door_state"] == "open"
        # Locked: it stays shut, and the move goes no farther than this side of it.
        current = server.get(path, headers=_headers(gm))
        response = server.put(path, json={"scene_wall": {"door_state": "locked"}}, headers={**_headers(gm), "If-Match": current.headers["ETag"]})
        assert response.status_code == 200, response.text
        _place(field, "token", 0)
        _brann_acts(field)
        if guard in _approach(field)["attack:longsword"]:
            held = _run(RPGCombatExtension.take_combat_action(str(gm.id), encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
            assert held["moved"]["opened"] == [] and held["moved"]["end"][0] <= 3 and held["moved"]["reached"] is False
        assert server.get(path, headers=_headers(gm)).json()["scene_wall"]["door_state"] == "locked"
    finally:
        server.delete(path, headers=_headers(gm))
