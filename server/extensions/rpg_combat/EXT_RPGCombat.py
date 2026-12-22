# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat extension: encounters (BLL_RPGCombat), and the abilities the AI GM runs a fight with:
start one (from a scene's tokens, or named characters), roll initiative, pass the turn, end it, and
read the order. The AI GM acts as the campaign's GM, under the same rules as a human one."""

from typing import Any, ClassVar, Optional

from fastapi import HTTPException

from zephyrex.extensions.AbstractExtensionProvider import AbstractStaticExtension, ability, backend_selector, loaded_ability
from zephyrex.extensions.rpg_combat.BLL_RPGCombat import (
    CombatActionRequest,
    CombatOptionsRequest,
    CombatantManager,
    EncounterManager,
    RollRequest,
)
from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneManager  # type: ignore[import-not-found]
from zephyrex.lib.Dependencies import Dependencies, EXT_Dependency
from zephyrex.lib.OffLoop import off_loop


class RPGCombatExtension(AbstractStaticExtension):
    name: ClassVar[str] = "rpg_combat"
    version: ClassVar[str] = "0.1.0"
    description: ClassVar[str] = "Encounters: combatants in initiative order, rounds and turns, run by the campaign's GM"
    dependencies: ClassVar[Dependencies] = Dependencies(
        [
            EXT_Dependency(
                name="rpg_core",
                friendly_name="Rpg Core",
                optional=False,
                reason="An encounter belongs to a campaign, whose GM runs it",
            ),
            EXT_Dependency(
                name="rpg_dice",
                friendly_name="Rpg Dice",
                optional=False,
                reason="Initiative is rolled under the campaign's rules pack",
            ),
            EXT_Dependency(
                name="rpg_scene",
                friendly_name="Rpg Scene",
                optional=False,
                reason="An encounter may be fought on a scene, its combatants the scene's tokens",
            ),
            EXT_Dependency(
                name="genealogy",
                friendly_name="Genealogy",
                optional=False,
                reason="A combatant is one of genealogy's persons",
            ),
        ]
    )

    @classmethod
    @backend_selector
    def backend_for(cls, ability_name: str, arguments: dict[str, Any]) -> Optional[str]:
        """Which backend serves this call (the operator's framework selector, sf 72f51160): the
        campaign's, as the wiki says (by campaign_id, an encounter's campaign or a person's), for a campaign kept in an external tabletop; None (this
        extension's own) for a native campaign, an unknown one, or a wiki with no campaign_backend.
        Only keyword arguments reach a selector, so a positional campaign stays native."""
        from zephyrex.lib.Environment import env
        from zephyrex.pydantic2.registry import ModelRegistry

        # An fvtt: id is always Foundry's (the wiki's rule): no lookup.
        if any(str(arguments.get(key) or "").startswith("fvtt:") for key in ("campaign_id", "scene_id", "encounter_id", "person_id")):
            return "foundry"
        registry = ModelRegistry.attached()
        ask = None if registry is None else loaded_ability(registry, "rpg_core", "campaign_backend")
        if ask is None:
            return None
        campaign_id = arguments.get("campaign_id")
        if not campaign_id and arguments.get("encounter_id"):
            encounter = EncounterManager.trusted(registry)._find(EncounterManager, str(arguments["encounter_id"]))
            campaign_id = None if encounter is None else encounter.campaign_id
        person_id = arguments.get("person_id")
        if not campaign_id and not person_id:
            return None
        answer = ask(registry, str(env("SYSTEM_ID")), campaign_id=campaign_id, person_id=person_id)
        if hasattr(answer, "__await__"):
            from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run

            answer = _cache_sync_run(answer)
        backend = (answer or {}).get("backend")
        return None if backend in (None, "", "native") else str(backend)

    @classmethod
    def encounters(cls, requester_id: str) -> EncounterManager:
        manager: EncounterManager = cls.as_requester(EncounterManager, requester_id)
        return manager

    @classmethod
    @ability("start_encounter")
    @off_loop
    def start_encounter(
        cls,
        requester_id: str,
        campaign_id: str,
        scene_id: Optional[str] = None,
        person_ids: Optional[list[str]] = None,
        name: Optional[str] = None,
        hidden_person_ids: Optional[list[str]] = None,
        dispositions: Optional[dict[str, dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        """Start a fight in a campaign: its combatants are ``person_ids`` (characters of the campaign),
        or else every character with a token on ``scene_id`` (hidden tokens stay hidden combatants).
        With ``scene_id``, each combatant is linked to its token on that scene (``scene_token_id``;
        none for a person with no token there). Initiative is rolled under the campaign's pack and round 1 begins; a combatant with no stats
        to roll is listed in ``unrolled`` with why, and acts last until the GM sets theirs.
        Who fights whom comes from each combatant's own dispositions in the wiki toward the others
        (toward a person, else toward the party): hostile or enraged is hostile, and hostility runs
        both ways; someone with none on record stays neutral, not an enemy for being present, and is
        returned in ``open_choices`` (with the options to choose from). ``dispositions`` overrides
        a person's stance by person id: {disposition: friendly|neutral|hostile, hostile_to: [person
        ids]}. set_disposition changes it mid-fight.
        The campaign's GM only. Returns the encounter in initiative order."""
        given = {person_id: dict(change or {}) for person_id, change in (dispositions or {}).items()}
        wrong = [one.get("disposition") for one in given.values() if one.get("disposition") not in (None, "friendly", "neutral", "hostile")]
        if wrong:
            raise HTTPException(status_code=422, detail={"message": f"A disposition is friendly, neutral or hostile, not {wrong[0]!r}"})
        encounters = cls.encounters(requester_id)
        combatants = cls.as_requester(CombatantManager, requester_id)
        encounter = encounters.create(campaign_id=campaign_id, scene_id=scene_id, name=name or "Encounter")
        hidden = set(hidden_person_ids or [])
        if person_ids:
            # Each listed person on scene_id fights as their token there, as a fight from the scene's
            # tokens does (Zephyrex RPG, scen280: every combatant read back with no token).
            tokens: dict[str, str] = {}
            if scene_id is not None:
                for token in cls.as_requester(SceneManager, requester_id).tokens_for(scene_id):
                    if token.entity_id:
                        tokens.setdefault(token.entity_id, token.token_id)
            for person_id in person_ids:
                combatants.create(
                    encounter_id=encounter.id, person_id=person_id, scene_token_id=tokens.get(person_id), is_hidden=person_id in hidden
                )
        elif scene_id is not None:
            for token in cls.as_requester(SceneManager, requester_id).tokens_for(scene_id):
                if token.entity_id:
                    combatants.create(
                        encounter_id=encounter.id,
                        person_id=token.entity_id,
                        scene_token_id=token.token_id,
                        is_hidden=token.hidden or token.entity_id in hidden,
                    )
        choices = encounters.assign_stances(encounter, given)
        rolled = encounters.roll_initiative_for(encounter.id, RollRequest())
        rolled.open_choices = choices
        if not rolled.combatants:
            return rolled.model_dump()
        # The fight starts even when some couldn't be rolled (no sheet, no rule to roll them by): they
        # act last and are listed, with why, until the GM sets their initiative.
        started = encounters.start_for(encounter.id)
        started.unrolled = rolled.unrolled
        started.open_choices = choices
        return started.model_dump()

    @classmethod
    @ability("combat_options")
    @off_loop
    def combat_options(cls, requester_id: str, encounter_id: str, person_id: str) -> dict[str, Any]:
        """A combatant's legal choices now, for a decision model to pick among: {turn, action_available,
        reaction: {available, trigger}, actions: [{id, kind, name, needs_target, targets, slot_levels,
        summary, approach_targets, outcomes}], targets: [{person_id, name, hostile, hp, distance_ft}],
        reach, hp, hp_max}. Its weapon attacks come from its sheet and the system pack; on the encounter's
        scene an action's targets are those in its reach or range, and a melee attack's approach_targets
        those a move first brings closer (take_combat_action with approach=true); a thrown melee weapon
        (a Dagger) lists there too those it reaches only by a throw, so a stab can close in. An attack roll's
        outcomes, by target, say before it is rolled what it can bring under the pack: {target_ac,
        hit_at, on_hit, on_miss, on_crit, on_fumble, save_dc}, plain sentences; a saving-throw spell's
        are the target's save against its DC. Unarmed Strike's Grapple and Shove come as kind "unarmed"
        (unarmed:grapple, unarmed:shove-prone, unarmed:shove-push): the target's Strength or Dexterity
        save, its better, against 8 + Strength modifier + Proficiency Bonus; none on a target more than
        a size larger, and a push only where the square straight behind is free. Conditions count: an
        action's ``advantage`` and ``disadvantage`` name, by target, why its roll has either (a Prone
        target within 5 ft, a Prone attacker, a Grappled one attacking anyone but its grappler, beyond
        normal range); both on one roll cancel, and hit_at says so. A Grappled combatant has no
        approach (Speed 0) and is offered unarmed:escape (kind "unarmed", needs_target false): the
        better of Athletics or Acrobatics against its grappler's DC. A Prone one's approach stands up
        first with half its Speed. The campaign's GM only."""
        body = CombatOptionsRequest(person_id=person_id)
        return cls.encounters(requester_id).combat_options_for(encounter_id, body).model_dump()

    @classmethod
    @ability("take_combat_action")
    @off_loop
    def take_combat_action(
        cls,
        requester_id: str,
        encounter_id: str,
        person_id: str,
        action_id: str,
        target_ids: Optional[list[str]] = None,
        slot_level: Optional[int] = None,
        use_reaction: bool = False,
        approach: bool = False,
    ) -> dict[str, Any]:
        """Take one of combat_options' actions, resolved on the server by the pack's rules (an attack:
        d20 + modifier + Proficiency Bonus against AC, a natural 20 a Critical Hit, the damage taken
        from the target's hit points). Anything combat_options doesn't offer now is refused. Returns
        {hit, critical, roll, total, target_ac, damage, damage_roll, target_hp, target_defeated, steps}.
        approach=true takes a melee attack at one of its approach_targets: the combatant moves toward the
        target first (up to its Speed, never through a wall or another token) and attacks if it then
        reaches; otherwise it takes the Dash toward it instead (name "Dash", no attack, the action spent).
        A target in both targets and approach_targets (a thrown weapon's) is closed in on with approach=true
        and thrown at without it. The move opens a closed door on its way (``moved.opened``, the wall ids);
        a locked or barred door stays shut.
        Either way ``moved`` says where it went. An attack or harmful spell on someone who wasn't an
        enemy makes the two enemies, both ways (``provoked`` true): each is then offered the other as a
        hostile target. A grapple or shove (kind "unarmed") returns the save (saved, save_dc,
        save_ability, roll, total; hit is a failed save) and what it did: ``condition`` (Grappled or
        Prone, written to the character's lasting state as set_condition does) or ``pushed_to`` (the
        token's new square). unarmed:escape returns the check (roll, total, save_dc, save_ability the
        skill used; hit is an escape) and, on a success, ``ended_condition`` "Grappled". ``released``
        lists anyone no longer Grappled because of the action (an escape, a grappler that fell, or that
        moved or was pushed out of range); ending the fight releases every grapple. An approach by a
        Prone combatant says ``moved.stood_up``. The campaign's GM only."""
        body = CombatActionRequest(
            person_id=person_id, action_id=action_id, target_ids=target_ids or [], slot_level=slot_level, use_reaction=use_reaction,
            approach=approach,
        )
        return cls.encounters(requester_id).take_combat_action_for(encounter_id, body).model_dump()

    @classmethod
    @ability("set_disposition")
    @off_loop
    def set_disposition(
        cls,
        requester_id: str,
        encounter_id: str,
        person_id: str,
        disposition: Optional[str] = None,
        hostile_to: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Change a combatant's stance mid-fight: its ``disposition`` toward the party (friendly,
        neutral, hostile) and/or whom it is ``hostile_to`` (person ids; [] is a surrender, the party
        a betrayal). Hostility runs both ways, so this moves both directions at once. Returns the
        encounter in initiative order with each combatant's disposition and hostile_to, and any
        open choices left. The campaign's GM only."""
        return cls.encounters(requester_id).set_disposition_for(encounter_id, person_id, disposition, hostile_to).model_dump()

    @classmethod
    @ability("join_encounter")
    @off_loop
    def join_encounter(
        cls,
        requester_id: str,
        encounter_id: str,
        person_id: str,
        disposition: Optional[str] = None,
        hostile_to: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Someone not yet in a fight joins it mid-way (a blow at a bystander on the scene): linked to
        their token on the fight's scene, their hit points from their sheet, their own initiative
        rolled and placed in the order (whose turn it is doesn't move; one with no stats to roll is
        listed in ``unrolled``). Their stance comes from the wiki, or ``disposition`` (friendly,
        neutral, hostile) and ``hostile_to`` (person ids in the fight); the others' stay as set. The
        campaign's GM only. Returns the encounter in initiative order, with any open choices."""
        return cls.encounters(requester_id).join_for(encounter_id, person_id, disposition, hostile_to).model_dump()

    @classmethod
    @ability("defeat_combatant")
    @off_loop
    def defeat_combatant(cls, requester_id: str, encounter_id: str, person_id: str, defeated: bool = True) -> dict[str, Any]:
        """Take someone out of a fight by the table's word (a death the story keeps), or back in with
        ``defeated`` false. Out, their turns are skipped, they leave every target list, any grapple
        they're in ends, the turn passes on if it was theirs, and the fight ends when no foe is left
        standing (status "ended"). The campaign's GM only. Returns the encounter in initiative order."""
        return cls.encounters(requester_id).defeat_for(encounter_id, person_id, defeated).model_dump()

    @classmethod
    @ability("check_morale")
    @off_loop
    def check_morale(cls, requester_id: str, encounter_id: str, leader_id: Optional[str] = None) -> dict[str, Any]:
        """Test the nerve of a running fight's losing side (the operator, 2026-12-16): anyone whose side
        has lost its leader (``leader_id``, whoever leads it by the story) or half its number, or who
        is clearly beaten (half their hit points or fewer, two foes standing to each on their side),
        makes a DC 10 Wisdom save. One who fails flees or surrenders, for the GM to narrate: they turn
        neutral, hostile to no one, and a fight with no foe left ends. Each cause tests a fighter once a
        fight, so this is safe to call after every blow. Player characters, those friendly to the
        party and those whose stat block is immune to being frightened (an Animated Armor) are never
        tested. Returns {encounter_id, checks: [{person_id, name, cause ("leader_lost" |
        "half_lost" | "beaten"), dc, roll, total, held, steps}], broke: [person ids], encounter_ended}.
        The campaign's GM only."""
        return cls.encounters(requester_id).check_morale_for(encounter_id, leader_id)

    @classmethod
    @ability("use_feature")
    @off_loop
    def use_feature(cls, requester_id: str, person_id: str, feature: str, count: int = 1) -> dict[str, Any]:
        """Spend uses of a character's limited feature (Second Wind; ``count`` for a pool such as Lay On
        Hands), in a fight or out of one: ``feature`` is its slug, as person_actions lists it with its
        uses. What it does is the GM's to narrate; the server only counts it. A Short or Long Rest gives
        back what the feature says. Refused (422) for a feature not on the sheet or without a limit, or
        with too few uses left. Returns {person_id, feature, used, uses: {max, left, recovers}}. The
        campaign's GM only."""
        from zephyrex.extensions.rpg_combat.Recovery import campaign_of_person, recovery_for

        registry = cls.encounters(requester_id).model_registry
        return recovery_for(registry, requester_id, campaign_of_person(registry, person_id)).use_feature(person_id, feature, count)

    @classmethod
    @ability("export_state")
    @off_loop
    def export_state(cls, requester_id: str, campaign_id: str) -> dict[str, Any]:
        """The campaign's table state now, as a small blob to keep per line of play and hand back to
        restore_state when a fork starts from that line (Zephyrex RPG, 2026-12-19). It holds what
        changes in play: characters' hit points, conditions and spent slots, feature uses, Hit Point
        Dice and Exhaustion; every token's scene and square; doors open or closed; and each fight not over,
        with its round, turn and combatants. Versioned ("version"). The campaign's GM only."""
        return cls.encounters(requester_id).export_state_for(campaign_id)

    @classmethod
    @ability("restore_state")
    @off_loop
    def restore_state(cls, requester_id: str, campaign_id: str, state: dict[str, Any]) -> dict[str, Any]:
        """Put a campaign's table back as an export_state blob has it: characters' state, tokens (one
        made since removed, one removed since made again), doors, and fights (one started since is
        ended; one running then runs again at its round and turn). Restore the wiki first: where
        people are, dispositions there and items are the wiki's. Returns {restored: counts,
        not_restored: what couldn't be put back, to say so}. A blob of another version or campaign,
        or not as export_state makes it, is refused before anything is written. The campaign's GM
        only."""
        return cls.encounters(requester_id).restore_state_for(campaign_id, state)

    @classmethod
    @ability("roll_initiative")
    @off_loop
    def roll_initiative(cls, requester_id: str, encounter_id: str, reroll: bool = False) -> dict[str, Any]:
        """Roll initiative for an encounter's combatants who have none (everyone with ``reroll``),
        under the campaign's pack. The campaign's GM only. Returns the order, and who couldn't roll."""
        return cls.encounters(requester_id).roll_initiative_for(encounter_id, RollRequest(reroll=reroll)).model_dump()

    @classmethod
    @ability("start_combat")
    @off_loop
    def start_combat(cls, requester_id: str, encounter_id: str) -> dict[str, Any]:
        """Begin an encounter in setup: round 1, the first in initiative order to act."""
        return cls.encounters(requester_id).start_for(encounter_id).model_dump()

    @classmethod
    @ability("next_turn")
    @off_loop
    def next_turn(cls, requester_id: str, encounter_id: str) -> dict[str, Any]:
        """Pass the turn to the next combatant still fighting; after the last, a new round begins.
        Returns the order with ``current_combatant_id`` and ``round``."""
        return cls.encounters(requester_id).next_turn_for(encounter_id).model_dump()

    @classmethod
    @ability("end_encounter")
    @off_loop
    def end_encounter(cls, requester_id: str, encounter_id: str) -> dict[str, Any]:
        """End an encounter. The campaign's GM only."""
        return cls.encounters(requester_id).end_for(encounter_id).model_dump()

    @classmethod
    @ability("encounter_order")
    @off_loop
    def encounter_order(cls, requester_id: str, encounter_id: str) -> dict[str, Any]:
        """An encounter in initiative order: round, whose turn it is, each combatant's initiative and
        whether they're defeated (hidden ones for the GM only)."""
        return cls.encounters(requester_id).order_for(encounter_id).model_dump()

    @classmethod
    @ability("current_encounter")
    @off_loop
    def current_encounter(cls, requester_id: str, campaign_id: str) -> Optional[dict[str, Any]]:
        """A campaign's fight in progress in initiative order, or None. Each combatant carries its hp and
        hp_max for the GM (a player sees their own). For the GM, ``over_by_sides`` and
        ``over_reason`` say when it is over by its sides: "foes_down" (its enemies are down; the VTT ends
        such a fight at the next turn or blow) or "no_hostiles" (from round 2, no one in it is hostile;
        the GM or the host ends it)."""
        found = cls.encounters(requester_id).current_for(campaign_id)
        return None if found is None else found.model_dump()

    @classmethod
    @ability("rest")
    @off_loop
    def rest(
        cls, requester_id: str, campaign_id: str, person_ids: list[str], kind: str, hit_dice: Optional[int] = None
    ) -> dict[str, Any]:
        """A rest for characters of the campaign, as its rules pack says (srd-5e: ``short`` or
        ``long``). A Short Rest spends Hit Point Dice (each rolled plus the Constitution modifier, at
        least 1) one at a time until the character is whole or its dice, or ``hit_dice`` at most, run
        out; a Long Rest restores all hit points and Hit Point Dice and takes one Exhaustion level
        off. A character below the hit points a rest needs is listed with ``refused``. Refused while
        a fight is running (Initiative interrupts a rest) or when the pack has no rest rules.
        Returns {kind, rested: [{person_id, name, hp_before, hp, hp_max, hit_dice, exhaustion,
        conditions, rolls, refused?}]}. The campaign's GM only."""
        from zephyrex.extensions.rpg_combat.Recovery import recovery_for

        registry = cls.encounters(requester_id).model_registry
        recovery = recovery_for(registry, requester_id, campaign_id)
        strangers = [one for one in person_ids if _campaign_of(registry, one) != str(campaign_id)]
        if strangers:
            raise HTTPException(status_code=422, detail={"message": "Every character resting must be the campaign's"})
        return recovery.rest_all(list(person_ids), kind, hit_dice)

    @classmethod
    @ability("set_condition")
    @off_loop
    def set_condition(cls, requester_id: str, person_id: str, condition: str, present: bool = True) -> dict[str, Any]:
        """Give a character a condition (``present``), or take it off: the pack's conditions (srd-5e:
        Blinded … Unconscious), named in any case. Exhaustion goes up or down one level instead, ends
        at 0, and ``dies`` is true at its last. Returns the character's state: {person_id, condition,
        present, dies, hp, hp_max, hit_dice, exhaustion, conditions}. The campaign's GM only;
        character_sheet shows the state too."""
        from zephyrex.extensions.rpg_combat.Recovery import campaign_of_person, recovery_for

        registry = cls.encounters(requester_id).model_registry
        return recovery_for(registry, requester_id, campaign_of_person(registry, person_id)).set_condition(person_id, condition, present)

    @classmethod
    @ability("use_item")
    @off_loop
    def use_item(cls, requester_id: str, person_id: str, item_instance_id: str, quantity: int = 1) -> dict[str, Any]:
        """A character uses ``quantity`` of an item they carry (items_carried's item_instance_id). A
        consumable the rules pack knows does what it says, once per unit (srd-5e: a Potion of
        Healing heals 2d4+2, up to the maximum, and ends Unconscious), and is spent (the wiki's
        spend_item); another consumable is just spent; anything else is refused (422: narrate it, or
        test it). 409 when they don't carry it. Returns {person_id, item_instance_id, name, used,
        effect: {healing, rolled} | null, spent, left, hp, hp_max, hit_dice, exhaustion,
        conditions}. The campaign's GM only."""
        from zephyrex.extensions.rpg_combat.Recovery import campaign_of_person, recovery_for

        registry = cls.encounters(requester_id).model_registry
        return recovery_for(registry, requester_id, campaign_of_person(registry, person_id)).use_item(person_id, item_instance_id, quantity)

    @classmethod
    @ability("cast_spell")
    @off_loop
    def cast_spell(
        cls, requester_id: str, person_id: str, spell: str, slot_level: Optional[int] = None, target_ids: Optional[list[str]] = None
    ) -> dict[str, Any]:
        """A spell cast outside a fight (the operator, 2026-12-14): ``spell`` is its slug, as
        person_actions lists it. It spends the slot (``slot_level``, one of its slot_levels; none, the
        lowest) and applies what combat would (heal, spell attack, saving throw, damage that never
        misses) to the one target's lasting hit points (``target_ids``: the caster's own id for
        themself); a spell person_actions shows with resolves null only spends its slot, for the GM
        to narrate. It starts no fight. Returns take_combat_action's shape with encounter_id null.
        Refused (422) for a spell not on the sheet, a cantrip given a slot, no slot left, a target
        outside the campaign, or while the caster is in a running fight (take_combat_action casts it
        there). The campaign's GM only."""
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CastSpellRequest

        body = CastSpellRequest(person_id=person_id, spell=spell, slot_level=slot_level, target_ids=list(target_ids or []))
        return cls.encounters(requester_id).cast_spell_for(body).model_dump()

    @classmethod
    @ability("person_actions")
    @off_loop
    def person_actions(cls, requester_id: str, person_id: str) -> dict[str, Any]:
        """What a character can use outside a fight, for an actions bar's menus (the operator,
        2026-12-14: "we need an actual spell and ability menus in the actions bar"): {person_id, name,
        encounter_id (a fight they're in that isn't over: its turn's choices are combat_options'),
        spells: [{slug, name, level (0 a cantrip), castable, slot_levels, casting_time, range,
        needs_target, resolves ("heal" | "damage" | null: what the server applies; null, the GM
        narrates), summary}], slots: {"1": {max, left}…} (since the last rest), pact: {level, max,
        left} | null, features: [{slug, name, kind, summary, uses: {max, left, recovers} | null (no limit)}], tools:
        [{slug, name, ability, proficient}] (a check names the slug: rpg_dice's test)}. Only what is
        on the sheet is listed: a spell it lacks isn't the character's to cast. The campaign's GM or
        the character's player."""
        return cls.encounters(requester_id).person_actions_for(person_id).model_dump()


def _campaign_of(registry: Any, person_id: str) -> Optional[str]:
    from zephyrex.extensions.rpg_combat.Recovery import campaign_of_person

    try:
        return campaign_of_person(registry, person_id)
    except HTTPException:
        return None
