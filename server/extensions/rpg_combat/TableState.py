# SPDX-License-Identifier: AGPL-3.0-or-later
"""A campaign's table state as a small blob, and putting it back (Zephyrex RPG, 2026-12-19: a chat fork
from before a brawl still had the brawl's fallen down). The VTT keeps no history, so the caller saves
a blob per line (export_state) and hands back the one its fork starts from (restore_state). A restore
is an ordinary write, so the next export holds the restored branch: forks of forks need nothing more.

The blob holds what changes in play, not the scenes or sheets themselves: each character's lasting
state (hit points, conditions, spent slots, feature uses and Hit Point Dice, Exhaustion), every token on the
campaign's scenes (where it stands and on which scene, so one moved, added or removed comes back as
it was), each door's open or closed state, and each fight not over (its round and turn, and every
combatant's hit points, down, stance and grapple). What the wiki keeps (where people are, their
dispositions, items carried and loot) the caller restores in the wiki first; what no one keeps is
listed in ``not_restored``."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

VERSION = 1

# What a restore can't put back, said so the narrator never pretends it did.
NOT_KEPT = [
    "coins (the VTT keeps none: the sheet's coins are the wiki's)",
    "items carried and loot dropped where someone fell (the wiki's: restore it there)",
    "where people are in the wiki, and their dispositions there (the wiki's: restore it there)",
]

_STATE = ("hp", "hit_dice_spent", "exhaustion", "conditions", "slots_spent", "pact_spent", "features_spent")
_TOKEN = (
    "scene_id", "scene_level_id", "person_id", "name", "x", "y", "width", "height", "elevation", "rotation",
    "sight_range", "sight_angle", "disposition", "is_hidden",
)
_FIGHT = ("status", "round", "current_combatant_id", "last_hostile_round")
_COMBATANT = (
    "person_id", "scene_token_id", "initiative", "tiebreak", "roll_off", "is_defeated", "is_hidden", "hp", "hp_max",
    "reaction_round", "action_round", "disposition", "hostile_to", "grappled_by", "morale",
)


def _live(rows: Any) -> list[Any]:
    return [row for row in rows if not getattr(row, "deleted_at", None)]


def _fields(row: Any, names: tuple[str, ...]) -> dict[str, Any]:
    """The named fields that aren't empty (a blob stored every turn stays small)."""
    out = {}
    for name in names:
        value = getattr(row, name, None)
        if value is not None:
            out[name] = value
    return out


class _Reading:
    """A campaign's rows that a blob covers, read once."""

    def __init__(self, manager: Any, campaign_id: str) -> None:
        from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CharacterStateManager, CombatantManager, EncounterManager
        from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneManager, SceneTokenManager, SceneWallManager  # type: ignore[import-not-found]

        trusted = manager._trusted
        self.people = [str(one.id) for one in _live(trusted(PersonManager).list(campaign_id=campaign_id))]
        self.states = {
            str(row.person_id): row for person in self.people for row in _live(trusted(CharacterStateManager).list(person_id=person))
        }
        self.scenes = [str(one.id) for one in _live(trusted(SceneManager).list(campaign_id=campaign_id))]
        self.tokens = {str(row.id): row for scene in self.scenes for row in _live(trusted(SceneTokenManager).list(scene_id=scene))}
        self.doors = {
            str(row.id): row
            for scene in self.scenes
            for row in _live(trusted(SceneWallManager).list(scene_id=scene))
            if (getattr(row, "door_type", None) or "none") != "none"
        }
        self.fights = {
            str(row.id): row for row in _live(trusted(EncounterManager).list(campaign_id=campaign_id)) if row.status != "ended"
        }
        self.combatants = {
            fight: {str(row.id): row for row in _live(trusted(CombatantManager).list(encounter_id=fight))} for fight in self.fights
        }


def export_state(manager: Any, campaign_id: str) -> dict[str, Any]:
    """The campaign's table state now, as a blob for restore_state."""
    seen = _Reading(manager, campaign_id)
    return {
        "version": VERSION,
        "campaign_id": campaign_id,
        "states": [{"person_id": person, **_fields(row, _STATE)} for person, row in seen.states.items()],
        "tokens": [{"id": token_id, **_fields(row, _TOKEN)} for token_id, row in seen.tokens.items()],
        "doors": {door_id: row.door_state for door_id, row in seen.doors.items()},
        "fights": [
            {
                "id": fight_id,
                **_fields(row, _FIGHT),
                "combatants": [{"id": one_id, **_fields(one, _COMBATANT)} for one_id, one in seen.combatants[fight_id].items()],
            }
            for fight_id, row in seen.fights.items()
        ],
    }


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message})


def _checked(blob: Any, campaign_id: str) -> dict[str, Any]:
    """The blob, or a refusal before anything is written: a version this server can't read, another
    campaign's, or not the shape export_state makes."""
    if not isinstance(blob, dict):
        raise _refuse("A table state is the object export_state returned")
    if blob.get("version") != VERSION:
        raise _refuse(f"This table state is version {blob.get('version')!r}; this server reads version {VERSION}")
    if blob.get("campaign_id") != campaign_id:
        raise _refuse("This table state is another campaign's")
    lists = {"states": "person_id", "tokens": "id", "fights": "id"}
    for key, ident in lists.items():
        rows = blob.get(key)
        if not isinstance(rows, list) or not all(isinstance(row, dict) and isinstance(row.get(ident), str) for row in rows):
            raise _refuse(f"This table state's {key} aren't as export_state makes them")
    for fight in blob["fights"]:
        combatants = fight.get("combatants")
        if not isinstance(combatants, list) or not all(isinstance(one, dict) and isinstance(one.get("id"), str) for one in combatants):
            raise _refuse("This table state's combatants aren't as export_state makes them")
    if not isinstance(blob.get("doors"), dict):
        raise _refuse("This table state's doors aren't as export_state makes them")
    return blob


def restore_state(manager: Any, campaign_id: str, blob: Any) -> dict[str, Any]:
    """Put the campaign's table back as the blob has it; returns what was restored (counts) and what
    couldn't be (``not_restored``). A fight started since is ended; one running then runs again at
    its round and turn. Refused, with nothing written, for a blob this server can't read."""
    from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CharacterStateManager, CombatantManager, EncounterManager
    from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneTokenManager, SceneWallManager  # type: ignore[import-not-found]

    saved = _checked(blob, campaign_id)
    seen = _Reading(manager, campaign_id)
    trusted = manager._trusted
    restored = {"fights_ended": 0, "fights": 0, "combatants": 0, "states": 0, "tokens": 0, "tokens_removed": 0, "doors": 0}
    missing: list[str] = []

    # Fights first: one started since is ended (its grapples with it; the characters' conditions
    # come back below), so nothing later reads a fight that wasn't there.
    wanted = {fight["id"]: fight for fight in saved["fights"]}
    fights = trusted(EncounterManager)
    for fight_id in seen.fights:
        if fight_id not in wanted:
            fights.update_trusted(id=fight_id, status="ended", current_combatant_id=None)
            restored["fights_ended"] += 1

    # Tokens: each one saved goes back to its scene and square (one since removed is made again,
    # with a new id); one made since is removed.
    tokens = trusted(SceneTokenManager)
    renamed: dict[str, str] = {}
    for token in saved["tokens"]:
        fields = {name: token.get(name) for name in _TOKEN if name in token}
        if fields.get("scene_id") not in seen.scenes:
            missing.append(f"token {token.get('name') or token['id']} (its scene is gone)")
            continue
        if token["id"] in seen.tokens:
            tokens.update_trusted(id=token["id"], **fields)
        else:
            # Made as the GM, as pilot_token makes one: a token the system owns is one the GM's own
            # list and edits can't see.
            mine = SceneTokenManager(requester_id=str(manager.requester.id), model_registry=manager.model_registry)
            renamed[token["id"]] = str(mine.create(**fields).id)
        restored["tokens"] += 1
    kept = {token["id"] for token in saved["tokens"]}
    for token_id in seen.tokens:
        if token_id not in kept:
            tokens.delete(id=token_id)
            restored["tokens_removed"] += 1

    # Doors open or closed as they were.
    walls = trusted(SceneWallManager)
    for door_id, state in saved["doors"].items():
        if door_id in seen.doors:
            if seen.doors[door_id].door_state != state:
                walls.update_trusted(id=door_id, door_state=state)
            restored["doors"] += 1
        else:
            missing.append("a door since removed from its map")

    # Each fight not over then: its round and turn, and each combatant as it stood.
    combatants = trusted(CombatantManager)
    for fight_id, fight in wanted.items():
        try:
            now = fights.get(id=fight_id)
        except HTTPException:
            now = None
        if now is None or getattr(now, "deleted_at", None):
            missing.append(f"a fight since deleted ({fight_id})")
            continue
        rows = {str(row.id): row for row in _live(combatants.list(encounter_id=fight_id))}
        listed = set()
        for one in fight["combatants"]:
            listed.add(one["id"])
            if one["id"] not in rows:
                missing.append(f"a combatant since removed from a fight ({one.get('person_id') or one['id']})")
                continue
            fields = {name: one.get(name) for name in _COMBATANT if name != "person_id"}
            if fields.get("scene_token_id") in renamed:
                fields["scene_token_id"] = renamed[fields["scene_token_id"]]
            combatants.update_trusted(id=one["id"], **fields)
            restored["combatants"] += 1
        for row_id in rows:
            if row_id not in listed:
                combatants.delete(id=row_id)
        fights.update_trusted(id=fight_id, **{name: fight.get(name) for name in _FIGHT})
        restored["fights"] += 1

    # Characters' lasting state; one with none then had none (full health, nothing spent).
    states = trusted(CharacterStateManager)
    saved_states = {state["person_id"]: state for state in saved["states"]}
    for person, state in saved_states.items():
        fields = {name: state.get(name) for name in _STATE}
        if person in seen.states:
            states.update_trusted(id=seen.states[person].id, **fields)
        elif person in seen.people:
            states.create(person_id=person, **{name: value for name, value in fields.items() if value is not None})
        else:
            missing.append(f"a character since removed ({person})")
            continue
        restored["states"] += 1
    for person, row in seen.states.items():
        if person not in saved_states:
            states.delete(id=row.id)
            restored["states"] += 1

    return {"restored": restored, "not_restored": missing + NOT_KEPT}
