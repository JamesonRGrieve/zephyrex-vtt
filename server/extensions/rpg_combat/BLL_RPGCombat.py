# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat: an encounter (a fight in a campaign, perhaps on a scene), its combatants, and the
initiative order it runs in, round by round.

The campaign's GM runs an encounter: they add combatants, roll initiative, start it, pass the turn and
end it. Initiative is rolled on the server under the campaign's rules pack (rpg_dice: its dice plus a
characteristic's bonus); ties go to the higher characteristic, then to a roll-off, as the pack says. A combatant with no stats to roll (an NPC without a sheet) keeps the initiative the GM sets.

The order is read by the GM, and by a player with a character in the campaign; hidden combatants are
the GM's alone. Round, the current combatant and the status are server-written: they change only
through start, next and end, never through an update.
"""

from __future__ import annotations

import json
import math

from typing import Any, Callable, ClassVar, Literal, Optional, Type

from fastapi import HTTPException
from pydantic import BaseModel as PlainModel
from pydantic import Field
from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager, PersonModel
from zephyrex.extensions.rpg_core.BLL_RPGCore import CampaignManager, CampaignModel  # type: ignore[import-not-found]
from zephyrex.extensions.AbstractExtensionProvider import loaded_ability
from zephyrex.extensions.rpg_combat.Attacks import Attack, Outcome, armor_class, attacks_for, modifier, outcome_of, outcome_of_many, resolve, without_block_weapons
from zephyrex.extensions.rpg_combat.Spells import KnownSpell, SpellAction, resolve_damage, resolve_heal, resolve_save, save_outcome_of, slots_for, spell_actions
from zephyrex.extensions.rpg_combat import Morale
from zephyrex.extensions.rpg_combat.Multiattack import plan_of, sequence, summary as multiattack_summary
from zephyrex.extensions.rpg_combat.Approach import Approach, approach, occupied_by, routes
from zephyrex.extensions.rpg_combat.Conditions import GRAPPLED, attack_mode, conditions_named, escape_of, footing
from zephyrex.extensions.rpg_combat.Maneuvers import Maneuver, maneuvers_for, push_square, size_allows
from zephyrex.extensions.rpg_combat.Maneuvers import outcome_of as maneuver_outcome_of, resolve as resolve_maneuver
from zephyrex.extensions.rpg_combat.Reach import Reached, feet_between, spell_reaches, spot_of, weapon_reaches
from zephyrex.extensions.rpg_combat.Stances import STANCES, Fighter, Stance, hostile_between, work_out
from zephyrex.extensions.rpg_dice.BLL_RPGDice import DiceManager, InitiativeRequest, live_draw  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.D20 import proficiency_bonus  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneManager, SceneModel, SceneTokenManager, SceneTokenModel  # type: ignore[import-not-found]
from zephyrex.lib.CustomRoute import ExposeIn, custom_route
from zephyrex.lib.Environment import env
from zephyrex.lib.Rooms import room_of
from zephyrex.logic.AbstractLogicManager import (
    AbstractBLLManager,
    ApplicationModel,
    ModelMeta,
    NameMixinModel,
    StringSearchModel,
    UpdateMixinModel,
)
from zephyrex.pydantic2.fastapi import RouterMixin
from zephyrex.pydantic2.registry import BaseModel  # type: ignore[attr-defined]

Status = Literal["setup", "running", "ended"]


def _walls_by_square(walls: list[Any], grid: float) -> dict[tuple[int, int], list[Any]]:
    """The walls each grid square's box meets (by each stretch's own bounding box), so a step checks
    only the walls in the squares its move spans: a stretch a move touches shares a point with it, and
    that point lies in a square both boxes meet."""
    found: dict[tuple[int, int], list[Any]] = {}
    for wall in walls:
        points = [(float(point[0]), float(point[1])) for point in wall.points]
        squares: set[tuple[int, int]] = set()
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            for column in range(math.floor(min(ax, bx) / grid), math.floor(max(ax, bx) / grid) + 1):
                for row in range(math.floor(min(ay, by) / grid), math.floor(max(ay, by) / grid) + 1):
                    squares.add((column, row))
        for square in squares:
            found.setdefault(square, []).append(wall)
    return found


def _through_doors(walls: list[Any]) -> list[Any]:
    """The walls an approach walks by: a closed door (not locked, barred or broken shut) is opened on
    the way, so it doesn't stop the move (Zephyrex RPG's scen316, 2026-12-20: a fighter behind a shut
    door never reached the fight). A locked or barred door stays a wall."""
    from dataclasses import replace

    return [replace(wall, door_state="open") if wall.door_type != "none" and wall.door_state == "closed" else wall for wall in walls]


def _wall_in_box(wall: Any, left: float, top: float, right: float, bottom: float) -> bool:
    """Whether any stretch of ``wall`` comes inside the box (by its own bounding box): a wall wholly
    outside can't block a move that stays inside it."""
    points = [(float(point[0]), float(point[1])) for point in wall.points]
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        if max(ax, bx) >= left and min(ax, bx) <= right and max(ay, by) >= top and min(ay, by) <= bottom:
            return True
    return False


class EncounterModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    CampaignModel.Reference.Optional,
    SceneModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["EncounterManager"]] = None
    status: Optional[Status] = Field("setup", description="setup, running or ended (start, end)")
    round: Optional[int] = Field(0, description="The round being fought; 0 before the start")
    current_combatant_id: Optional[str] = Field(None, description="Whose turn it is (next)")
    last_hostile_round: Optional[int] = Field(
        None, description="The last round in which a combatant attacked or cast a harmful spell (take_combat_action)"
    )
    table_comment: ClassVar[str] = "A fight in a campaign, perhaps on a scene; its GM runs it"

    class Create(BaseModel, CampaignModel.Reference.ID, SceneModel.Reference.ID.Optional):
        name: str = Field("Encounter")

    class Update(BaseModel):
        name: Optional[str] = None

    class Search(ApplicationModel.Search, CampaignModel.Reference.ID.Search, SceneModel.Reference.ID.Search):
        status: Optional[StringSearchModel] = None
        name: Optional[StringSearchModel] = None


class CombatantModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    EncounterModel.Reference.Optional,
    PersonModel.Reference.Optional,
    SceneTokenModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["CombatantManager"]] = None
    initiative: Optional[float] = Field(None, description="Rolled (or set by the GM); highest acts first")
    tiebreak: Optional[float] = Field(None, description="The initiative characteristic, which breaks ties")
    roll_off: Optional[int] = Field(None, description="A d10, for ties the characteristic leaves")
    is_defeated: Optional[bool] = Field(False, description="Out of the fight: skipped when the turn passes")
    is_hidden: Optional[bool] = Field(False, description="The GM's alone (an ambusher not yet seen)")
    hp: Optional[int] = Field(None, description="Hit points now, in this fight; from the sheet when first needed")
    hp_max: Optional[int] = Field(None, description="The hit point maximum, from the sheet")
    reaction_round: Optional[int] = Field(None, description="The round its reaction was used in; free again the next round")
    action_round: Optional[int] = Field(None, description="The round it took its action in, on its turn")
    disposition: Optional[Stance] = Field(None, description="Its stance toward the party in this fight (friendly, neutral, hostile)")
    hostile_to: Optional[str] = Field(None, description="Whom it is hostile to, person ids as JSON text; hostility runs both ways")
    grappled_by: Optional[str] = Field(
        None, description="Who grapples it in this fight (a person id): set by a grapple, cleared when it escapes or the grapple or fight ends"
    )
    morale: Optional[str] = Field(
        None, description="What its morale came to in this fight (causes held against, the one that broke it), as JSON text"
    )
    table_comment: ClassVar[str] = "A character in an encounter, with their initiative"

    class Create(
        BaseModel, EncounterModel.Reference.ID, PersonModel.Reference.ID.Optional, SceneTokenModel.Reference.ID.Optional
    ):
        name: Optional[str] = Field(None, description="Defaults to the character's name")
        initiative: Optional[float] = None
        is_hidden: bool = False

    class Update(BaseModel):
        name: Optional[str] = None
        initiative: Optional[float] = None
        is_defeated: Optional[bool] = None
        is_hidden: Optional[bool] = None

    class Search(ApplicationModel.Search, EncounterModel.Reference.ID.Search, PersonModel.Reference.ID.Search):
        name: Optional[StringSearchModel] = None


def _not_found(model: str) -> HTTPException:
    return HTTPException(
        status_code=404, detail={"message": f"Request searched {model} and could not find the required record."}
    )


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message})




def _hostile_of(combatant: Any) -> list[str]:
    """A combatant's own hostility (person ids), stored as JSON text."""
    raw = getattr(combatant, "hostile_to", None)
    if not raw:
        return []
    try:
        found = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(one) for one in found] if isinstance(found, list) else []


def _gms_of(campaign: Any) -> set[str]:
    """A campaign's GM: its owner, or its creator for a campaign made without one."""
    if campaign is None:
        return set()
    return {str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner}


def ordered(combatants: list[Any]) -> list[Any]:
    """Initiative order (p. 218): highest initiative first; ties to the higher characteristic, then
    the higher roll-off; combatants with no initiative yet last, by name."""

    def key(one: Any) -> tuple[Any, ...]:
        rolled = one.initiative is not None
        return (
            not rolled,
            -(one.initiative or 0),
            -(one.tiebreak if one.tiebreak is not None else -1),
            -(one.roll_off or 0),
            (one.name or "").casefold(),
            one.id,
        )

    return sorted(combatants, key=key)


class CharacterStateModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    PersonModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """What a fight, a rest or a potion leaves on a character, and outlasts the fight (Zephyrex RPG,
    2026-11-28: the story follows the game's state): hit points now, spent Hit Point Dice, the
    Exhaustion level and the conditions it has. No row, or no hp, is a character at its sheet's
    maximum with none spent and no condition (Recovery.py reads and writes it)."""

    Manager: ClassVar[Type["CharacterStateManager"]] = None
    hp: Optional[int] = Field(None, description="Hit points now; none = the sheet's maximum")
    hit_dice_spent: Optional[int] = Field(0, description="Hit Point Dice spent since the last Long Rest")
    exhaustion: Optional[int] = Field(0, description="The Exhaustion level (0 = none)")
    conditions: Optional[str] = Field(None, description="The conditions it has, names as JSON text")
    slots_spent: Optional[str] = Field(None, description="Spell slots spent since the last Long Rest, by slot level, as JSON text")
    pact_spent: Optional[int] = Field(0, description="Pact Magic slots spent since the last Short or Long Rest")
    features_spent: Optional[str] = Field(
        None, description="Feature uses spent since the rests that give them back, by feature slug, as JSON text"
    )
    table_comment: ClassVar[str] = "A character's state that outlasts a fight: hit points, spent Hit Point Dice, spell slots and feature uses, Exhaustion, conditions"

    class Create(BaseModel, PersonModel.Reference.ID):
        hp: Optional[int] = None
        hit_dice_spent: int = 0
        exhaustion: int = 0
        conditions: Optional[str] = None
        slots_spent: Optional[str] = None
        pact_spent: int = 0
        features_spent: Optional[str] = None

    class Update(BaseModel):
        hp: Optional[int] = None
        hit_dice_spent: Optional[int] = None
        exhaustion: Optional[int] = None
        conditions: Optional[str] = None
        slots_spent: Optional[str] = None
        pact_spent: Optional[int] = None
        features_spent: Optional[str] = None

    class Search(ApplicationModel.Search, PersonModel.Reference.ID.Search):
        pass


class CombatantOut(PlainModel):
    id: str
    name: Optional[str]
    person_id: Optional[str]
    scene_token_id: Optional[str]
    initiative: Optional[float]
    is_defeated: bool
    is_hidden: bool
    controlled: bool = Field(description="The requester's own character, or (for the GM) every combatant")
    disposition: Optional[str] = Field(None, description="Its stance toward the party in this fight")
    hostile_to: list[str] = Field(default_factory=list, description="The person ids it is hostile to")
    hp: Optional[int] = Field(None, description="Hit points now, in this fight; shown to the GM and for one's own character")
    hp_max: Optional[int] = Field(None, description="The hit point maximum; shown as hp is")


class Unrolled(PlainModel):
    combatant_id: str
    name: Optional[str]
    reason: str


class OrderOut(PlainModel):
    id: str
    name: Optional[str]
    campaign_id: Optional[str]
    scene_id: Optional[str]
    status: str
    round: int
    current_combatant_id: Optional[str]
    gm: bool
    combatants: list[CombatantOut]
    quiet_rounds: int = Field(
        0,
        description="Full rounds since the last in which anyone attacked or cast a harmful spell (healing, holds and dodges "
        "don't count); 0 while one is in this round's or the last's. A mechanical sign a fight has wound down",
    )
    over_by_sides: bool = Field(
        False, description="The fight is over by its sides (over_reason says how); a running one the GM or a host may end"
    )
    over_reason: Optional[str] = Field(
        None,
        description="foes_down: there were enemies and none still stands against anyone (the VTT ends such a fight itself "
        "at the next turn or blow); no_hostiles: from round 2 on, no one in it is hostile at all; else None",
    )
    unrolled: list[Unrolled] = Field(default_factory=list, description="Combatants a roll left without initiative")
    open_choices: list[dict[str, Any]] = Field(
        default_factory=list, description="Stances the record doesn't settle: {person_id, name, toward, toward_name, reason, options}"
    )


class OrderEnvelope(PlainModel):
    encounter: OrderOut


class RollRequest(PlainModel):
    reroll: bool = Field(False, description="Roll again for combatants who already have initiative")


class RollEnvelope(PlainModel):
    roll: RollRequest = Field(default_factory=RollRequest)


class ControlEnvelope(PlainModel):
    # Nothing to say beyond the encounter in the path; a POST's typed body all the same.
    control: dict[str, Any] = Field(default_factory=dict)


class CurrentRequest(PlainModel):
    campaign_id: str


class CurrentEnvelope(PlainModel):
    current: CurrentRequest


class CurrentOut(PlainModel):
    encounter: Optional[OrderOut]


class CombatOptionsRequest(PlainModel):
    person_id: str


class CombatOptionsEnvelope(PlainModel):
    combat_options: CombatOptionsRequest


class ReactionOut(PlainModel):
    available: bool
    trigger: Optional[str] = Field(None, description="What would provoke it; none until triggers are modelled")


class AttackOutcomeOut(PlainModel):
    target_ac: Optional[int] = Field(None, description="The target's AC, as the attack would roll against it; none for a saving throw")
    hit_at: str = Field(
        description="The total that hits, the attack's bonus and the d20 that needs (and any Disadvantage); for a saving-throw "
        "spell, the DC the target saves on, its bonus and the d20 that needs"
    )
    on_hit: str = Field(description="The damage a hit deals; for a saving-throw spell, a failed save's")
    on_miss: str = Field("No damage", description="The damage a miss deals; for a saving-throw spell, a successful save's (half or none)")
    on_crit: Optional[str] = Field(None, description="What the pack's natural high does; none when the pack has no critical hit, or for a save")
    on_fumble: Optional[str] = Field(None, description="What the pack's natural low does; none when the pack has no automatic miss, or for a save")
    save_dc: Optional[int] = Field(None, description="A saving-throw spell's DC; none for an attack roll")


class CombatActionOut(PlainModel):
    id: str
    kind: Literal["attack", "spell", "unarmed", "other"]
    resolves: Optional[Literal["heal", "damage"]] = Field(
        None,
        description='What it does to its target when it resolves: "heal" (hit points restored), "damage" (hit points taken, '
        'a weapon attack or a harmful spell), or none (a grapple, a shove, an escape: a condition or a move)',
    )
    name: str
    needs_target: bool
    targets: list[str] = Field(default_factory=list, description="The person ids it may target (in reach or range, on a scene)")
    slot_levels: list[int] = Field(default_factory=list, description="A levelled spell's castable slot levels (cantrips need none; slots aren't tracked yet)")
    summary: str
    advantage: dict[str, str] = Field(
        default_factory=dict,
        description="Targets its attack roll has Advantage against, by person id, and why (the target is Prone within 5 ft)",
    )
    disadvantage: dict[str, str] = Field(
        default_factory=dict, description="Targets its attack roll has Disadvantage against, by person id, and why (beyond normal range; an enemy close by)"
    )
    approach_targets: list[str] = Field(
        default_factory=list,
        description="A melee attack's targets out of reach that moving first brings closer: take it with approach=true to move "
        "(up to its Speed) and strike, or, still out of reach, to Dash toward them instead. A thrown melee weapon (a Dagger) also "
        "lists here those in its targets only by its throw: approach=true closes in and strikes, without it they are thrown at",
    )
    outcomes: dict[str, AttackOutcomeOut] = Field(
        default_factory=dict,
        description="An attack roll's outcomes before it is rolled, by target person id (its targets and approach targets), "
        "from the pack's attack rules: the total that hits, the damage on a hit, and what a natural high and low do",
    )


class CombatTargetOut(PlainModel):
    person_id: str
    name: str
    hostile: bool
    hp: Optional[int] = None
    distance_ft: Optional[int] = Field(None, description="How far away, on the encounter's scene; none when either has no token there")


class CombatOptionsOut(PlainModel):
    encounter_id: str
    person_id: str
    turn: bool = Field(description="Whether it's this combatant's turn")
    action_available: bool = Field(description="Its turn, and its action not yet taken this round")
    reaction: ReactionOut
    actions: list[CombatActionOut]
    targets: list[CombatTargetOut]
    reach: Literal["checked", "unchecked"] = Field(
        "unchecked",
        description="checked: targets are those in reach or range on the encounter's scene (one without a token there is offered "
        "unchecked); unchecked: no scene, no token for this combatant, or a pack without reach rules, so every target is offered",
    )
    hp: Optional[int] = None
    hp_max: Optional[int] = None


class CombatOptionsResultEnvelope(PlainModel):
    combat_options: CombatOptionsOut


class CombatActionRequest(PlainModel):
    person_id: str
    action_id: str
    target_ids: list[str] = Field(default_factory=list, max_length=1)
    slot_level: Optional[int] = None
    use_reaction: bool = Field(False, description="Take it as the combatant's reaction, off its turn")
    approach: bool = Field(
        False,
        description="A melee attack at one of its approach_targets: move toward the target first (up to the combatant's Speed) "
        "and attack if it then reaches; otherwise take the Dash toward it (the action spent, no attack). For a target in both "
        "targets and approach_targets (a thrown weapon's), approach=true moves and strikes; without it, it is thrown",
    )


class MovedOut(PlainModel):
    """An approach's move: the token's squares before and after (top-left, in grid squares), the
    squares and feet moved, whether it took the Dash (no attack then), and how far the target then is."""

    start: list[int]
    end: list[int]
    squares: int
    feet: int
    dashed: bool
    distance_ft: int
    reached: bool = Field(description="Whether the attack reaches the target from where it ended")
    stood_up: bool = Field(False, description="It was Prone and stood first, spending half its Speed (no longer Prone)")
    opened: list[str] = Field(
        default_factory=list, description="The closed doors (scene wall ids) it opened on its way, in order; a locked or barred door stays shut"
    )


class CombatActionEnvelope(PlainModel):
    combat_action: CombatActionRequest


class MenuSpellOut(PlainModel):
    slug: str
    name: str
    level: int = Field(description="0 for a cantrip")
    castable: bool = Field(description="A cantrip, or a slot of its level or higher is left")
    slot_levels: list[int] = Field(default_factory=list, description="The slot levels it could be cast with now")
    casting_time: Optional[str] = Field(None, description="action, bonus, reaction, minute… as its document says")
    range: Optional[str] = Field(None, description='"120 ft", "touch", "self"')
    needs_target: bool
    resolves: Optional[str] = Field(None, description='What the server applies when it is cast: "heal", "damage", or none (the GM narrates)')
    summary: str = ""


class MenuSlotOut(PlainModel):
    max: int
    left: int


class MenuPactOut(PlainModel):
    level: int
    max: int
    left: int


class MenuFeatureOut(PlainModel):
    slug: Optional[str]
    name: str
    kind: Optional[str] = Field(None, description="class-feature, species-trait or feat")
    summary: str = ""
    uses: Optional[dict[str, Any]] = Field(
        None, description='A limited feature\'s uses: {max, left, recovers: {short, long}, each "all" or a number}; none when it has no limit'
    )


class MenuToolOut(PlainModel):
    slug: str
    name: str
    ability: Optional[str]
    proficient: bool = Field(description="The sheet holds it: a check (rpg_dice's test, by slug) adds the Proficiency Bonus")


class PersonActionsOut(PlainModel):
    person_id: str
    name: Optional[str]
    encounter_id: Optional[str] = Field(None, description="The fight they're in that isn't over, if any: combat_options lists that turn's choices")
    spells: list[MenuSpellOut] = Field(default_factory=list)
    slots: dict[str, MenuSlotOut] = Field(default_factory=dict, description="Spell slots by level: the most and what's left since the last rest")
    pact: Optional[MenuPactOut] = None
    features: list[MenuFeatureOut] = Field(default_factory=list)
    tools: list[MenuToolOut] = Field(default_factory=list)


class CastSpellRequest(PlainModel):
    person_id: str
    spell: str = Field(description="The spell's slug, as person_actions lists it")
    slot_level: Optional[int] = Field(None, description="A levelled spell's slot (one of its slot_levels); none takes the lowest")
    target_ids: list[str] = Field(default_factory=list, max_length=1)


class CombatActionResultOut(PlainModel):
    encounter_id: Optional[str] = Field(None, description="The fight it was taken in; none for a spell cast outside one (cast_spell)")
    person_id: str
    action_id: str
    name: str
    target_id: Optional[str] = None
    hit: bool
    critical: bool
    roll: int
    natural_roll: Optional[int] = Field(
        None, description="A natural 20 (always hits, a Critical Hit) or 1 (always misses), as the SRD rules an attack roll"
    )
    total: int
    target_ac: Optional[int] = Field(None, description="The target's AC the roll was against; none for an escape (a skill check against a DC)")
    damage: int
    damage_roll: Optional[dict[str, Any]] = None
    dropped: int = Field(0, description="Things the target carried that now lie where it fell (defeated by this attack)")
    target_hp: Optional[int] = Field(None, description="The target's hit points after the damage")
    target_defeated: bool = False
    encounter_ended: bool = Field(False, description="No enemies are left standing, so the encounter ended (status \"ended\")")
    condition: Optional[str] = Field(None, description="A grapple or shove that landed: the condition the target now has (Grappled, Prone)")
    pushed_to: Optional[list[int]] = Field(None, description="A shove that pushed: the target token's new top-left square [column, row]")
    ended_condition: Optional[str] = Field(None, description="An escape that worked: the condition it ended on the one who acted (\"Grappled\")")
    released: list[str] = Field(
        default_factory=list, description="Person ids no longer Grappled because of this action (their grappler fell, or moved or was pushed out of range)"
    )
    provoked: bool = Field(
        False, description="The target wasn't hostile to the attacker before this: the attack made them enemies, both ways"
    )
    slot_level: Optional[int] = Field(None, description="A levelled spell: the slot level it was cast with (one of its slot_levels; spent)")
    healed: Optional[int] = Field(
        None,
        description="A healing spell: the hit points restored, never past the maximum (target_hp is after; damage_roll and "
        "steps keep the amount rolled)",
    )
    save_ability: Optional[str] = Field(None, description="A saving-throw spell: the ability the target saved with (roll and total are theirs)")
    save_dc: Optional[int] = Field(None, description="A saving-throw spell: the caster's spell save DC")
    saved: Optional[bool] = Field(None, description="A saving-throw spell: whether the target made the save")
    steps: list[dict[str, Any]] = Field(default_factory=list)
    moved: Optional[MovedOut] = Field(None, description="An approach (approach=true): the move made first")
    strikes: list[dict[str, Any]] = Field(
        default_factory=list,
        description="A Multiattack: each attack it made, in order (name, hit, critical, roll, total, damage, damage_roll, steps); it stops once the target falls. hit, damage and critical are the whole action's; roll, total, damage_roll and steps its first attack's",
    )


class CombatActionResultEnvelope(PlainModel):
    combat_action: CombatActionResultOut


class _Combat:
    """Reads as the system once a rule has passed, and who the campaign's GM is."""

    model_registry: Any
    requester: Any

    def _trusted(self, manager: type[Any]) -> Any:
        return manager.trusted(self.model_registry)

    def _find(self, manager: type[Any], record_id: Optional[str]) -> Any | None:
        if record_id is None:
            return None
        try:
            found = self._trusted(manager).get(id=record_id)
        except HTTPException:
            return None
        return None if getattr(found, "deleted_at", None) else found

    def _campaign_of(self, encounter: Any) -> Any | None:
        return self._find(CampaignManager, encounter.campaign_id)

    def _is_gm(self, campaign: Any) -> bool:
        return str(self.requester.id) in _gms_of(campaign)

    def _gm_encounter(self, encounter_id: str) -> tuple[Any, Any]:
        """The encounter and its campaign, for the campaign's GM; anyone else gets a 404."""
        encounter = self._find(EncounterManager, encounter_id)
        campaign = None if encounter is None else self._campaign_of(encounter)
        if encounter is None or not self._is_gm(campaign):
            raise _not_found("EncounterModel")
        return encounter, campaign


def _quiet_rounds(encounter: Any) -> int:
    """Full rounds of a running fight since the last hostile act: the rounds before this one, less
    those up to that act (a fight with none yet counts from its start)."""
    if (encounter.status or "setup") != "running":
        return 0
    finished = int(encounter.round or 0) - 1
    return max(0, finished - int(getattr(encounter, "last_hostile_round", None) or 0))


def over_by_sides(encounter: Any, members: list[Any], had_foes: bool = False) -> Optional[str]:
    """Whether a running fight is over by its sides (Zephyrex RPG, 2026-12-08, moving rpg-ai's foes_down
    here, the mechanics' home): "foes_down" when it had enemies (a hostile pair, or anyone whose
    disposition is hostile) and none still stands against anyone (no two standing combatants hostile,
    and no one hostile standing while anyone friendly stands); "no_hostiles" from round 2 on when no one
    is hostile at all (round 1's sides may be unsettled); else None. ``had_foes``: the caller knows it
    had enemies, though none is hostile now (their nerve broke)."""
    if (encounter.status or "setup") != "running":
        return None
    own = {str(one.person_id): _hostile_of(one) for one in members if one.person_id}

    def paired(group: list[Any]) -> bool:
        people = [one for one in group if one.person_id]
        return any(hostile_between(own, str(a.person_id), str(b.person_id)) for i, a in enumerate(people) for b in people[i + 1 :])

    def stance(group: list[Any], wanted: str) -> bool:
        return any(getattr(one, "disposition", None) == wanted for one in group)

    if not had_foes and not paired(members) and not stance(members, "hostile"):
        return "no_hostiles" if int(encounter.round or 0) >= 2 else None
    standing = [one for one in members if not one.is_defeated]
    if paired(standing) or (stance(standing, "hostile") and stance(standing, "friendly")):
        return None
    return "foes_down"


class EncounterManager(_Combat, AbstractBLLManager, RouterMixin):
    """Encounters, and running one: initiative, start, the turn, the end."""

    _model = EncounterModel

    def create(self, **kwargs: Any) -> Any:
        campaign = self._find(CampaignManager, kwargs.get("campaign_id"))
        if campaign is None or not self._is_gm(campaign):
            raise _not_found("CampaignModel")
        scene_id = kwargs.get("scene_id")
        if scene_id is not None:
            scene = self._find(SceneManager, scene_id)
            if scene is None or scene.campaign_id != campaign.id:
                raise _refuse("That scene isn't in this campaign")
        return super().create(**kwargs)

    def _members(self, encounter: Any) -> list[Any]:
        return self._trusted(CombatantManager).list(encounter_id=encounter.id)

    def _end_if_won(self, encounter: Any, had_foes: bool = False) -> bool:
        """End a running fight that is over (Zephyrex RPG, 2026-12-02: everyone but Ansel down, the
        fight ran on to round 9 with no one to target): over_by_sides' "foes_down". A fight with no
        hostility at all runs on (its "no_hostiles" is reported for the GM or a host to end).
        Ended as end_for ends one; True when it ended."""
        if over_by_sides(encounter, self._members(encounter), had_foes) != "foes_down":
            return False
        self._trusted(EncounterManager).update_trusted(id=encounter.id, status="ended", current_combatant_id=None)
        self._end_grapples(encounter, self._campaign_of(encounter), lambda one: True)  # a grapple lasts only the fight
        return True

    def order_for(self, encounter_id: str, unrolled: Optional[list[Unrolled]] = None) -> OrderOut:
        """The encounter in initiative order, as the requester may see it: the GM every combatant,
        a player with a character in the campaign those not hidden; anyone else a 404."""
        encounter = self._find(EncounterManager, encounter_id)
        campaign = None if encounter is None else self._campaign_of(encounter)
        if encounter is None or campaign is None:
            raise _not_found("EncounterModel")
        requester = str(self.requester.id)
        gm = self._is_gm(campaign)
        if not gm:
            players = {getattr(one, "user_id", None) for one in self._trusted(PersonManager).list(campaign_id=campaign.id)}
            if requester not in players:
                raise _not_found("EncounterModel")
        owners: dict[str, Optional[str]] = {}
        shown = []
        for one in ordered(self._members(encounter)):
            if one.is_hidden and not gm:
                continue
            if one.person_id and one.person_id not in owners:
                person = self._find(PersonManager, one.person_id)
                owners[one.person_id] = None if person is None else getattr(person, "user_id", None)
            controlled = gm or (one.person_id is not None and owners.get(one.person_id) == requester)
            shown.append(
                CombatantOut(
                    id=one.id,
                    name=one.name,
                    person_id=one.person_id,
                    scene_token_id=one.scene_token_id,
                    initiative=one.initiative,
                    is_defeated=bool(one.is_defeated),
                    is_hidden=bool(one.is_hidden),
                    controlled=controlled,
                    disposition=getattr(one, "disposition", None),
                    hostile_to=_hostile_of(one),
                    # Zephyrex RPG's story_check read combat_options on every narrated line only for these.
                    hp=one.hp if controlled else None,
                    hp_max=one.hp_max if controlled else None,
                )
            )
        reason = over_by_sides(encounter, self._members(encounter)) if gm else None
        current = encounter.current_combatant_id
        if current is not None and not any(one.id == current for one in shown):
            current = None  # a hidden combatant's turn: players see no one's
        return OrderOut(
            id=encounter.id,
            name=encounter.name,
            campaign_id=encounter.campaign_id,
            scene_id=encounter.scene_id,
            status=encounter.status or "setup",
            round=int(encounter.round or 0),
            current_combatant_id=current,
            gm=gm,
            combatants=shown,
            unrolled=unrolled or [],
            quiet_rounds=_quiet_rounds(encounter),
            # Read over every combatant, hidden ones too, so the GM's alone: a player's "not over" would
            # tell of a hidden foe.
            over_by_sides=gm and reason is not None,
            over_reason=reason if gm else None,
        )

    def roll_initiative_for(self, encounter_id: str, body: RollRequest) -> OrderOut:
        """Roll initiative for the combatants who have none (all of them with ``reroll``) under the
        campaign's pack; those with no stats to roll keep what the GM set, and are listed."""
        encounter, _ = self._gm_encounter(encounter_id)
        dice = DiceManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        combatants = self._trusted(CombatantManager)
        unrolled: list[Unrolled] = []
        for one in self._members(encounter):
            if one.initiative is not None and not body.reroll:
                continue
            if one.person_id is None:
                unrolled.append(Unrolled(combatant_id=one.id, name=one.name, reason="No character to roll for"))
                continue
            try:
                rolled = dice.initiative_for(InitiativeRequest(person_id=one.person_id))
            except HTTPException as error:
                detail = error.detail if isinstance(error.detail, dict) else {}
                unrolled.append(
                    Unrolled(combatant_id=one.id, name=one.name, reason=str(detail.get("message", "No stats to roll")))
                )
                continue
            # Server-written (a roll, never a client's value): update_trusted, outside the Update schema.
            combatants.update_trusted(
                id=one.id, initiative=float(rolled.total), tiebreak=float(rolled.value), roll_off=live_draw(10)
            )
        return self.order_for(encounter.id, unrolled)

    def start_for(self, encounter_id: str) -> OrderOut:
        """Start the fight: round 1, the first in the order to act. A combatant with no initiative yet
        (nothing on their sheet to roll, the GM's number not set) doesn't hold the fight up: they act
        after everyone who has one, in name order, and are listed as waiting until the GM sets it.
        Nothing is rolled for them that the pack doesn't state (operator: fights start before every
        sheet is built)."""
        encounter, campaign = self._gm_encounter(encounter_id)
        if encounter.status == "ended":
            raise _refuse("This encounter has ended")
        # Every combatant's hit points from its sheet now, not at its first turn (Zephyrex RPG, run105e:
        # the fight's state read "None hit points" for those who hadn't acted yet).
        system_id = str(DiceManager.trusted(self.model_registry).system_id_of(campaign))
        for one in self._members(encounter):
            person = self._find(PersonManager, one.person_id) if one.person_id else None
            if person is not None and one.hp_max is None:
                self._fill_hit_points(campaign, one, self._sheet(person, system_id)[1])
        members = ordered(self._members(encounter))
        acting = [one for one in members if not one.is_defeated]
        if not acting:
            raise _refuse("No one is left to fight")
        self._trusted(EncounterManager).update_trusted(
            id=encounter.id, status="running", round=1, current_combatant_id=acting[0].id
        )
        waiting = [
            Unrolled(combatant_id=one.id, name=one.name, reason="No initiative yet: acts last until the GM sets it")
            for one in members
            if one.initiative is None
        ]
        return self.order_for(encounter.id, waiting)

    def next_turn_for(self, encounter_id: str) -> OrderOut:
        """Pass the turn to the next combatant still fighting; after the last, a new round begins. A
        fight with no enemies left standing ends instead (status "ended")."""
        encounter, _ = self._gm_encounter(encounter_id)
        if encounter.status == "ended":
            # Ended by its last enemy falling: passing the turn after that blow is a no-op, not an error.
            return self.order_for(encounter.id)
        if encounter.status != "running":
            raise _refuse("This encounter isn't running")
        if self._end_if_won(encounter):
            return self.order_for(encounter.id)
        members = ordered(self._members(encounter))
        acting = [one for one in members if not one.is_defeated]
        if not acting:
            raise _refuse("No one is left to fight")
        ids = [one.id for one in members]
        at = ids.index(encounter.current_combatant_id) if encounter.current_combatant_id in ids else -1
        round_ = int(encounter.round or 1)
        following = [one for one in members[at + 1 :] if not one.is_defeated]
        if following:
            upcoming = following[0]
        else:
            upcoming, round_ = acting[0], round_ + 1
        self._trusted(EncounterManager).update_trusted(id=encounter.id, round=round_, current_combatant_id=upcoming.id)
        return self.order_for(encounter.id)

    def join_for(
        self, encounter_id: str, person_id: str, disposition: Optional[str] = None, hostile_to: Optional[list[str]] = None
    ) -> OrderOut:
        """Someone joins a fight under way (Zephyrex RPG, scen292: a slap at the constable, who wasn't
        fighting, landed on someone who was): as their token on the fight's scene when they have one,
        their hit points from their sheet, their own initiative rolled (no one else's), placed in the
        order without moving whose turn it is. Their stance is the wiki's, or ``disposition`` and
        ``hostile_to``; everyone else's stays as the fight has it. The campaign's GM only."""
        encounter, campaign = self._gm_encounter(encounter_id)
        if encounter.status == "ended":
            raise _refuse("This encounter is over")
        if disposition is not None and disposition not in STANCES:
            raise _refuse(f"A disposition is friendly, neutral or hostile, not {disposition!r}")
        members = self._members(encounter)
        if any(one.person_id == person_id for one in members):
            raise _refuse("That character is in this encounter already")
        if hostile_to is not None and any(one not in {other.person_id for other in members} for one in hostile_to):
            raise _refuse("hostile_to names someone who isn't in this encounter")
        token = None
        if encounter.scene_id:
            mine = [one for one in self._trusted(SceneTokenManager).list(scene_id=encounter.scene_id) if one.person_id == person_id]
            token = min(mine, key=lambda one: str(one.id)) if mine else None
        row = CombatantManager(requester_id=str(self.requester.id), model_registry=self.model_registry).create(
            encounter_id=encounter.id,
            person_id=person_id,
            scene_token_id=None if token is None else token.id,
            is_hidden=bool(getattr(token, "is_hidden", False)),
        )
        unrolled: list[Unrolled] = []
        try:
            rolled = DiceManager(requester_id=str(self.requester.id), model_registry=self.model_registry).initiative_for(
                InitiativeRequest(person_id=person_id)
            )
            self._trusted(CombatantManager).update_trusted(
                id=row.id, initiative=float(rolled.total), tiebreak=float(rolled.value), roll_off=live_draw(10)
            )
        except HTTPException as error:
            detail = error.detail if isinstance(error.detail, dict) else {}
            unrolled.append(Unrolled(combatant_id=row.id, name=row.name, reason=str(detail.get("message", "No stats to roll"))))
        person = self._find(PersonManager, person_id)
        if person is not None:
            system_id = str(DiceManager.trusted(self.model_registry).system_id_of(campaign))
            self._fill_hit_points(campaign, self._trusted(CombatantManager).get(id=row.id), self._sheet(person, system_id)[1])
        change: dict[str, Any] = {}
        if disposition is not None:
            change["disposition"] = disposition
        if hostile_to is not None:
            change["hostile_to"] = hostile_to
        choices = self.assign_stances(encounter, {person_id: change} if change else None)
        order = self.order_for(encounter.id, unrolled)
        order.open_choices = choices
        return order

    def defeat_for(self, encounter_id: str, person_id: str, defeated: bool = True) -> OrderOut:
        """Take a combatant out of the fight (``defeated``), or back in, by the table's word: a death
        the story keeps that no blow here made (Zephyrex RPG, 2026-12-19). Out, they're skipped when
        the turn passes and no longer a target; any grapple they're in ends; the turn passes on if it
        was theirs; and the last enemy out ends the fight, as a blow that downs them does. The
        campaign's GM only."""
        encounter, campaign = self._gm_encounter(encounter_id)
        if encounter.status == "ended":
            raise _refuse("This encounter is over")
        row = next((one for one in self._members(encounter) if one.person_id == person_id), None)
        if row is None:
            raise _refuse("That character isn't in this encounter")
        self._trusted(CombatantManager).update_trusted(id=row.id, is_defeated=bool(defeated))
        if not defeated or encounter.status != "running":
            return self.order_for(encounter.id)
        self._end_grapples(encounter, campaign, lambda one: str(one.grappled_by) == str(person_id) or one.id == row.id)
        if self._end_if_won(self._trusted(EncounterManager).get(id=encounter.id)):
            return self.order_for(encounter.id)
        if encounter.current_combatant_id == row.id and any(not one.is_defeated for one in self._members(encounter)):
            return self.next_turn_for(encounter.id)
        return self.order_for(encounter.id)

    def _gm_campaign(self, campaign_id: str) -> Any:
        """The campaign, for its GM; anyone else gets a 404."""
        campaign = self._find(CampaignManager, campaign_id)
        if campaign is None or not self._is_gm(campaign):
            raise _not_found("CampaignModel")
        return campaign

    def export_state_for(self, campaign_id: str) -> dict[str, Any]:
        """The campaign's table state now, as a blob for restore_state_for (TableState.py)."""
        from zephyrex.extensions.rpg_combat.TableState import export_state

        self._gm_campaign(campaign_id)
        return export_state(self, campaign_id)

    def restore_state_for(self, campaign_id: str, state: Any) -> dict[str, Any]:
        """Put the campaign's table back as an exported blob has it (TableState.py)."""
        from zephyrex.extensions.rpg_combat.TableState import restore_state

        self._gm_campaign(campaign_id)
        return restore_state(self, campaign_id, state)

    def end_for(self, encounter_id: str) -> OrderOut:
        encounter, campaign = self._gm_encounter(encounter_id)
        self._trusted(EncounterManager).update_trusted(id=encounter.id, status="ended", current_combatant_id=None)
        self._end_grapples(encounter, campaign, lambda one: True)  # a grapple lasts only the fight
        return self.order_for(encounter.id)

    def current_for(self, campaign_id: str) -> Optional[OrderOut]:
        """A campaign's fight in progress (running, else the newest still in setup), for anyone who
        may read it; none when there is none."""
        found = [one for one in self._trusted(EncounterManager).list(campaign_id=campaign_id) if one.status != "ended"]
        if not found:
            return None
        found.sort(key=lambda one: (one.status != "running", -(one.created_at.timestamp() if one.created_at else 0)))
        try:
            return self.order_for(found[0].id)
        except HTTPException:
            return None

    def person_actions_for(self, person_id: str) -> PersonActionsOut:
        """What a character can use outside a fight, for an actions bar (Zephyrex RPG, 2026-12-14, the
        operator: "we need an actual spell and ability menus in the actions bar"): every spell on
        their sheet (castable now or not, and what the server would apply), their slots left since
        the last rest, their features, and the pack's tools with which they hold. For the
        campaign's GM or the character's player."""
        from zephyrex.extensions.rpg_combat.Menu import slot_table, spell_entries, summary_of, tool_entries
        from zephyrex.extensions.rpg_modules.BLL_RPGModules import ModuleRecordManager  # type: ignore[import-not-found]
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        dice = DiceManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        person, campaign, _ = dice._character(person_id)
        pack = dice._pack_for(campaign)
        system_id = str(dice.system_id_of(campaign))
        self._rows_cache: dict[str, list[Any]] = {}  # read only: the sheet once
        _, resources, _ = self._sheet(person, system_id)
        spells, _, progression = self._spells_of(person, system_id)
        reading: dict[str, Any] = {}
        left: dict[int, int] = {}
        if spells:
            caster_level = int(resources.get("level") or dice._level(person_id, campaign, True) or 1)
            left, reading = self._slots_left(campaign, pack, person_id, progression, caster_level)
        slots, pact = slot_table(reading) if reading else ({}, None)
        held = self._system_traits(system_id, person_id)
        ranked = {str(row.trait_id) for row in self._rows_of(person_id) if (row.rank or 0) >= 1}
        features = [trait for trait in held if trait.kind in ("class-feature", "species-trait", "feat")]
        documents: dict[str, dict[str, Any]] = {}
        if features:
            records = self._trusted(ModuleRecordManager)
            for record in records.list(filters=[FieldComparison(records.Model, "entity_id", "in", [one.id for one in features])], entity_type="trait") or []:
                documents.setdefault(str(record.entity_id), record.data or {})
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        uses = Recovery(self.model_registry, campaign).feature_uses(str(person_id)) if features else {}
        encounter_id = None
        for encounter in self._trusted(EncounterManager).list(campaign_id=campaign.id) or []:
            if encounter.status != "ended" and any(
                str(one.person_id) == str(person_id) for one in self._trusted(CombatantManager).list(encounter_id=encounter.id)
            ):
                encounter_id = str(encounter.id)
                break
        del self._rows_cache
        return PersonActionsOut(
            person_id=str(person.id),
            name=getattr(person, "name", None),
            encounter_id=encounter_id,
            spells=[MenuSpellOut(**one) for one in spell_entries(spells, left)],
            slots={level: MenuSlotOut(**one) for level, one in slots.items()},
            pact=None if pact is None else MenuPactOut(**pact),
            features=sorted(
                (
                    MenuFeatureOut(
                        slug=trait.slug, name=trait.name or "", kind=trait.kind, uses=uses.get(str(trait.slug)),
                        summary=summary_of(documents.get(str(trait.id)) or {"description": {"value": getattr(trait, "description", None) or ""}}),
                    )
                    for trait in features
                ),
                key=lambda one: one.name.casefold(),
            ),
            tools=[
                MenuToolOut(**one)
                for one in tool_entries(pack, {str(trait.slug) for trait in held if trait.kind == "tool" and str(trait.id) in ranked})
            ],
        )

    def cast_spell_for(self, body: CastSpellRequest) -> CombatActionResultOut:
        """A spell cast outside a fight (Zephyrex RPG, 2026-12-14, the operator: "Both recommended
        options"): one on the caster's sheet, by slug. It spends the slot (a levelled spell's: the
        lowest left of its level or higher, or slot_level), and applies what combat would (a heal, a
        spell attack against the target's AC, a saving throw against the caster's DC, damage that
        never misses) to the target's lasting hit points (Recovery: 0 brings the pack's at-zero
        condition); a spell with nothing to apply only spends its slot, for the GM to narrate. It
        starts no fight. Refused for a spell the sheet lacks, without a slot left, or while the caster
        is in a running fight (take_combat_action casts it there). Returns take_combat_action's
        shape, with encounter_id none. The campaign's GM only."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        dice = DiceManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        person, campaign, gm = dice._character(body.person_id)
        if not gm:
            raise _not_found("PersonModel")
        for encounter in self._trusted(EncounterManager).list(campaign_id=campaign.id) or []:
            if encounter.status == "running" and any(
                str(one.person_id) == str(body.person_id) for one in self._trusted(CombatantManager).list(encounter_id=encounter.id)
            ):
                raise _refuse("They're in a running fight: take_combat_action casts it there (combat_options lists it)")
        pack = dice._pack_for(campaign)
        system_id = str(dice.system_id_of(campaign))
        self._rows_cache: dict[str, list[Any]] = {}  # read only until the slot is spent
        scores, resources, _ = self._sheet(person, system_id)
        spells, casting, progression = self._spells_of(person, system_id)
        known = next((one for one in spells if one.slug == body.spell), None)
        if known is None:
            raise _refuse(f"{getattr(person, 'name', None) or 'They'} hold no spell {body.spell!r}; person_actions lists their spells")
        level = int(resources.get("level") or dice._level(body.person_id, campaign, True) or 1)
        bonus = resources.get("proficiency-bonus")
        proficiency = int(bonus) if bonus is not None else proficiency_bonus(pack, max(1, level))
        left, reading = self._slots_left(campaign, pack, body.person_id, progression, level)
        spell_level = int((known.data or {}).get("level") or 0)
        slot: Optional[int] = None
        if spell_level:
            usable = sorted(at for at, count in left.items() if count > 0 and at >= spell_level)
            if not usable:
                raise _refuse(f"No slot of level {spell_level} or higher is left for {known.name}; a rest restores them")
            slot = usable[0] if body.slot_level is None else body.slot_level
            if slot not in usable:
                raise _refuse(f"{known.name} can be cast now with a slot of level {', '.join(str(one) for one in usable)}")
        elif body.slot_level is not None:
            raise _refuse("A cantrip takes no spell slot")
        found = spell_actions(pack, [known], casting, scores, proficiency, level, left)
        action = found[0] if found else None
        target_id = body.target_ids[0] if body.target_ids else None
        if action is not None and target_id is None:
            raise _refuse(f"Name {known.name}'s target (target_ids): the caster's own id for themself")
        target = None if target_id is None else self._find(PersonManager, target_id)
        if target_id is not None and (target is None or str(getattr(target, "campaign_id", None)) != str(campaign.id)):
            raise _refuse("The target must be a character of this campaign")
        del self._rows_cache
        if slot is not None:
            self._spend_slot(campaign, body.person_id, slot, reading)
        hit, critical, roll, total, damage = False, False, 0, 0, 0
        damage_roll: Optional[dict[str, Any]] = None
        healed: Optional[int] = None
        save = None
        target_ac: Optional[int] = None
        natural: Optional[int] = None
        steps: list[dict[str, Any]] = []
        if action is not None and action.kind == "heal":
            healed, damage_roll = resolve_heal(action, live_draw, slot)
            hit, steps = healed > 0, list(action.steps)
        elif action is not None and action.kind == "damage":
            damage, damage_roll = resolve_damage(action, live_draw, slot)
            hit, steps = damage > 0, list(action.steps)
        elif action is not None and action.kind == "save":
            target_scores, target_proficiency = self._save_bonus_of(campaign, pack, str(target_id), str(action.save_ability or "")) or ({}, 0)
            save = resolve_save(pack, action, target_scores, live_draw, slot, target_proficiency)
            hit, damage, damage_roll, roll, total, steps = save.damage > 0, save.damage, save.damage_roll, save.roll, save.total, list(save.steps)
        elif action is not None and action.attack is not None:
            target_scores, target_resources, _ = self._sheet(target, system_id)
            target_ac = armor_class(pack, target_scores, target_resources.get("armor-class"), self._worn(pack, str(target_id)))
            attack = action.attack if slot is None else Attack(**{**vars(action.attack), "damage": action.at(slot)})
            outcome = resolve(pack, attack, target_ac, live_draw)
            hit, critical, damage, damage_roll = outcome.hit, outcome.critical, outcome.damage, outcome.damage_roll
            roll, total, steps = outcome.roll, outcome.total, list(outcome.steps)
            natural = roll if roll in (1, int(pack["test"].get("die", 20))) else None
        target_hp: Optional[int] = None
        if target_id is not None:
            recovery = Recovery(self.model_registry, campaign)
            now = recovery.state(str(target_id))["hp"]
            if now is not None and healed is not None:
                # Restored, not rolled: capped at the maximum (Zephyrex RPG's scen301, 2026-12-19).
                was = int(now)
                now = recovery.set_hp(str(target_id), was + healed)["hp"]
                healed = max(0, int(now) - was) if now is not None else healed
            elif now is not None and hit and damage:
                now = recovery.set_hp(str(target_id), int(now) - damage)["hp"]
            target_hp = None if now is None else int(now)
        cast = {"step": "cast", "spell": known.slug, "slot": slot, "applied": None if action is None else action.kind}
        return CombatActionResultOut(
            encounter_id=None, person_id=body.person_id, action_id=f"spell:{known.slug}", name=known.name, target_id=target_id,
            hit=hit, critical=critical, roll=roll, natural_roll=natural, total=total, target_ac=target_ac,
            damage=0 if healed is not None else damage, damage_roll=damage_roll, slot_level=slot, healed=healed,
            save_ability=action.save_ability if save is not None and action is not None else None,
            save_dc=action.dc if save is not None and action is not None else None,
            saved=save.saved if save is not None else None,
            target_hp=target_hp, target_defeated=target_hp == 0, steps=[cast, *steps],
        )

    # Combat choices (rpg-ai's decision models pick only among these) and their resolution.

    def _system_traits(self, system_id: str, person_id: str) -> list[Any]:
        """The system's traits this person's sheet holds: only those, by id, never the system's whole
        table (about 4.7K rows, read whole per call until the operator's "Fix the trait table problem",
        2026-12-14: dev's traits table took 50K sequential scans). Each trait is read once per call (a
        manager serves one call); the person's rows are read as _rows_of says."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        cache: dict[str, Any] = self.__dict__.setdefault("_traits_by_id", {})
        ids = sorted({str(row.trait_id) for row in self._rows_of(person_id) if row.trait_id is not None})
        missing = [one for one in ids if one not in cache]
        if missing:
            traits = self._trusted(TraitManager)
            for trait in traits.list(filters=[FieldComparison(traits.Model, "id", "in", missing)]) or []:
                cache[str(trait.id)] = trait
            for one in missing:
                cache.setdefault(one, None)
        return [cache[one] for one in ids if cache[one] is not None and str(cache[one].game_system_id) == str(system_id)]

    def _rows_of(self, person_id: str) -> list[Any]:
        """A person's sheet rows: read once per person within a read-only call (combat_options, which
        sets ``_rows_cache``), else read fresh, as a call that writes them (a spell slot spent) needs."""
        cache: Optional[dict[str, list[Any]]] = self.__dict__.get("_rows_cache")
        if cache is None:
            return list(self._trusted(PersonTraitManager).list(person_id=person_id))
        if person_id not in cache:
            cache[person_id] = list(self._trusted(PersonTraitManager).list(person_id=person_id))
        return cache[person_id]

    def _sheet(self, person: Any, system_id: str) -> tuple[dict[str, float], dict[str, float], list[str]]:
        """The person's ability scores and resources by slug, and the weapons on their sheet."""
        traits = {trait.id: trait for trait in self._system_traits(system_id, person.id) if trait.campaign_id is None}
        scores: dict[str, float] = {}
        resources: dict[str, float] = {}
        weapons: list[str] = []
        for row in self._rows_of(person.id):
            trait = traits.get(row.trait_id)
            if trait is None or not trait.slug:
                continue
            if trait.kind == "characteristic" and row.value is not None:
                scores[trait.slug] = float(row.value)
            elif trait.kind == "resource" and row.value is not None:
                resources[trait.slug] = float(row.value)
            elif trait.kind == "weapon":
                weapons.append(trait.slug)
        return scores, resources, weapons

    def _saves_of(self, person: Any, system_id: str) -> set[str]:
        """The saving throws a person is proficient in: their sheet's rows of the system's "save"
        templates (rpg_traits 008), by slug (``dexterity-save``)."""
        saves = {trait.id: trait.slug for trait in self._system_traits(system_id, person.id) if trait.kind == "save" and trait.campaign_id is None}
        return {str(saves[row.trait_id]) for row in self._rows_of(person.id) if row.trait_id in saves and (row.rank or 0) >= 1}

    @staticmethod
    def _proficiency_of(pack: dict[str, Any], resources: dict[str, float]) -> int:
        """A sheet's Proficiency Bonus: its own, else its Level's by the pack's table; none (0) when it
        holds neither, never guessed."""
        if resources.get("proficiency-bonus") is not None:
            return int(resources["proficiency-bonus"])
        if resources.get("level") is not None and pack.get("proficiency"):
            return int(proficiency_bonus(pack, max(1, int(resources["level"]))))
        return 0

    def _spells_of(self, person: Any, system_id: str) -> tuple[list[KnownSpell], Optional[str], Optional[str]]:
        """The spells on a person's sheet with their module documents, their spellcasting ability and
        its progression (their class's module document's ``spellcasting``: ability, progression; none
        for a non-caster)."""
        from zephyrex.extensions.rpg_modules.BLL_RPGModules import ModuleRecordManager  # type: ignore[import-not-found]
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        traits = {trait.id: trait for trait in self._system_traits(system_id, person.id) if trait.kind in ("spell", "class")}
        held = [traits[row.trait_id] for row in self._rows_of(person.id) if row.trait_id in traits]
        if not held:
            return [], None, None
        records = self._trusted(ModuleRecordManager)
        data: dict[str, dict[str, Any]] = {}
        for record in records.list(filters=[FieldComparison(records.Model, "entity_id", "in", [one.id for one in held])], entity_type="trait") or []:
            data.setdefault(str(record.entity_id), record.data or {})
        casting_of = next((((data.get(str(one.id)) or {}).get("spellcasting") or {}) for one in held if one.kind == "class"), {})
        casting, progression = casting_of.get("ability"), casting_of.get("progression")
        spells = [
            KnownSpell(slug=str(one.slug or one.id), name=str(one.name or ""), data=data[str(one.id)])
            for one in held
            if one.kind == "spell" and str(one.id) in data
        ]
        return spells, casting, progression

    def _slots_left(self, campaign: Any, pack: dict[str, Any], person_id: str, progression: Optional[str], level: int) -> tuple[dict[int, int], dict[str, Any]]:
        """A caster's spell slots left now (slot level → count, Pact Magic's at its level included),
        and the reading behind it: the pack's tables at their level, less what they've spent since
        their last rest (rpg_combat.Recovery's character state)."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        slots, pact = slots_for(pack, progression, level)
        row = Recovery(self.model_registry, campaign).row(person_id)
        try:
            spent = {int(at): int(count) for at, count in json.loads(getattr(row, "slots_spent", None) or "{}").items()}
        except (TypeError, ValueError):
            spent = {}
        left = {at: max(0, count - spent.get(at, 0)) for at, count in slots.items()}
        pact_left = 0
        if pact is not None:
            pact_left = max(0, pact[0] - int(getattr(row, "pact_spent", 0) or 0))
            left[pact[1]] = left.get(pact[1], 0) + pact_left
        reading = {"slots": slots, "spent": spent, "pact": None if pact is None else {"count": pact[0], "level": pact[1], "left": pact_left}}
        return left, reading

    def _spend_slot(self, campaign: Any, person_id: str, slot: int, reading: dict[str, Any]) -> None:
        """One slot of this level spent: a Pact Magic slot when the pact's level is this one and one is
        left, else a spell slot."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        recovery = Recovery(self.model_registry, campaign)
        pact = reading.get("pact")
        if pact and pact["level"] == slot and pact["left"] > 0:
            recovery.write(person_id, pact_spent=pact["count"] - pact["left"] + 1)
            return
        spent = dict(reading.get("spent") or {})
        spent[slot] = spent.get(slot, 0) + 1
        recovery.write(person_id, slots_spent=json.dumps({str(at): count for at, count in spent.items()}))

    def _fighter(self, encounter: Any, campaign: Any, person_id: str) -> tuple[Any, Any, dict[str, Any], list[Attack], int, list[SpellAction]]:
        """A combatant's row, person, pack, attacks, AC and damaging cantrips, its hit points filled
        from the sheet."""
        combatant = next(
            (one for one in self._trusted(CombatantManager).list(encounter_id=encounter.id) if one.person_id == person_id), None
        )
        if combatant is None:
            raise _refuse("That character isn't in this encounter")
        dice = DiceManager.trusted(self.model_registry)
        pack = dice._pack_for(campaign)
        if not pack.get("attack"):
            raise _refuse(f"{pack['system']}'s pack has no attack rules yet")
        person = self._find(PersonManager, person_id)
        scores, resources, carried = self._sheet(person, str(dice.system_id_of(campaign)))
        self._resources = resources  # its Speed, if the sheet states one (an approach's move)
        by_slug = {one["slug"]: one for one in pack.get("weapons") or []}
        block = dice.stat_block_of(person_id, pack)
        # A scenario can leave them only what they carry (the wiki's weapons_carried_only; operator,
        # 2026-12-22: The Tavern Start's fists-only brawl had Brannoc swing his block's Mace).
        if getattr(person, "weapons_carried_only", None):
            carried = without_block_weapons(pack, block, carried)
        # And the weapons they carry (the wiki's items_carried: a built pregen's kit), by the pack's
        # weapon names (Zephyrex RPG, 2026-11-29: a pregen with a greatsword in hand had no attack).
        from zephyrex.extensions.rpg_scene.WikiItems import carried_by  # type: ignore[import-not-found]

        by_name = {str(one["name"]).casefold(): one["slug"] for one in pack.get("weapons") or []}
        # A named story weapon fights as its SRD base (the wiki's base_name; Vault Author, 2026-12-07:
        # Grull's Morningstar is a Morningstar).
        for item in carried_by(self.model_registry, str(env("SYSTEM_ID")), person_id) or []:
            slug = by_name.get(str(item.get("name") or "").casefold()) or by_name.get(str(item.get("base_name") or "").casefold())
            if slug is not None and slug not in carried:
                carried.append(slug)
        weapons = [by_slug[slug] for slug in carried if slug in by_slug]
        # A creature built from a stat block (npc_sheet) attacks with the block's natural weapons too.
        self._block = block  # its Multiattack and saving throws, read by the caller (combat_options, the save branch)
        for index, natural in enumerate(one for one in (block or {}).get("attacks") or [] if one.get("category") == "natural"):
            weapons.append({**natural, "slug": f"{block['slug']}-natural-{index}"})  # type: ignore[index]
        # And the Unarmed Strike any creature can make, when the pack has one (Zephyrex RPG's run101,
        # 2026-12-05: "punches the stranger" matched none of a Tough's weapons, so the turn held).
        unarmed = pack.get("unarmed_strike")
        if unarmed and not any(one.get("slug") == unarmed["slug"] for one in weapons):
            weapons.append(unarmed)
        # The Proficiency Bonus on the sheet (an NPC's, by its CR), else by the character's Level.
        bonus = resources.get("proficiency-bonus")
        level = None if bonus is not None else dice._level(person_id, campaign, True)
        attacks = attacks_for(pack, weapons, scores, proficient=True, level=level)
        if bonus is not None:
            for one in attacks:
                one.to_hit += int(bonus)
                one.steps = [
                    step if step["step"] != "proficiency" else {"step": "proficiency", "value": int(bonus)} for step in one.steps
                ]
        # And an Improvised Weapon (a stool, a bottle), swung or thrown, with no Proficiency Bonus by the
        # pack's rule (Zephyrex RPG, scen292: "hurls a stool at the halfling" resolved as Brannoc's Mace).
        improvised = pack.get("improvised_weapon")
        if improvised and not any(one.id == f"attack:{improvised['slug']}" for one in attacks):
            attacks.extend(attacks_for(pack, [improvised], scores, proficient=bool(improvised.get("proficient")), level=level))
        # Their cantrips (Zephyrex RPG's run99, 2026-12-04: a wizard's "casts fire bolt" had no spell to resolve).
        spells, casting, progression = self._spells_of(person, str(dice.system_id_of(campaign)))
        caster_level = int(resources.get("level") or level or 1)
        proficiency = int(bonus) if bonus is not None else proficiency_bonus(pack, max(1, caster_level))
        # And their levelled spells, while a slot is left (operator's backlog: combat's spells, 2026-12-04).
        self._slot_reading: dict[str, Any] = {}
        slots_left: dict[int, int] = {}
        if spells:
            slots_left, self._slot_reading = self._slots_left(campaign, pack, person_id, progression, caster_level)
        cantrips = spell_actions(pack, spells, casting, scores, proficiency, caster_level, slots_left) if spells else []
        combatant = self._fill_hit_points(campaign, combatant, resources)
        return combatant, person, pack, attacks, armor_class(pack, scores, resources.get("armor-class"), self._worn(pack, person_id)), cantrips

    def _fill_hit_points(self, campaign: Any, combatant: Any, resources: dict[str, float]) -> Any:
        """A combatant's hp and hp_max from its sheet's hit points, once (none on the sheet leaves them
        unset): a fight starts from the hit points the last one (or a rest, or a potion) left."""
        if combatant.hp_max is not None or resources.get("hit-points") is None or combatant.person_id is None:
            return combatant
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        hp_max = int(resources["hit-points"])
        lasting = Recovery(self.model_registry, campaign).state(str(combatant.person_id))["hp"]
        hp = hp_max if lasting is None else min(int(lasting), hp_max)
        down = {"is_defeated": True} if hp == 0 else {}  # still down from the last fight
        self._trusted(CombatantManager).update_trusted(id=combatant.id, hp=hp, hp_max=hp_max, **down)
        return self._find(CombatantManager, combatant.id)

    def assign_stances(self, encounter: Any, overrides: Optional[dict[str, dict[str, Any]]] = None) -> list[dict[str, Any]]:
        """Each combatant's stance in the fight, from its current attitudes in the wiki toward the
        others (rpg_core's current_attitudes, read by rpg_combat.Stances), with ``overrides`` (person id → disposition and/or hostile_to)
        in their place; stored on the combatants. Returns the open choices the record leaves."""
        members = [one for one in self._trusted(CombatantManager).list(encounter_id=encounter.id) if one.person_id]
        fighters = []
        for one in members:
            person = self._find(PersonManager, one.person_id)
            fighters.append(Fighter(one.person_id, one.name or getattr(person, "name", None) or "", getattr(person, "kind", None) == "pc"))
        # The wiki's own reading of who regards whom how (resolved triggers, else the default),
        # through its ability, never its tables; as the GM, who may see every disposition.
        current_attitudes = loaded_ability(self.model_registry, "rpg_core", "current_attitudes")
        if current_attitudes is None:
            raise HTTPException(status_code=503, detail={"message": "The wiki's current_attitudes isn't loaded"})
        people = sorted({one.person_id for one in fighters})
        attitudes = current_attitudes(self.model_registry, str(self.requester.id), encounter.campaign_id, people) if people else {}
        # The stances already set on this encounter's combatants stay, unless an override replaces them.
        kept = {
            one.person_id: {"disposition": one.disposition, "hostile_to": _hostile_of(one)}
            for one in members
            if getattr(one, "disposition", None) is not None
        }
        worked = work_out(fighters, attitudes, {**kept, **(overrides or {})})
        combatants = self._trusted(CombatantManager)
        for one in members:
            combatants.update_trusted(
                id=one.id,
                disposition=worked.disposition.get(one.person_id),
                hostile_to=json.dumps(worked.hostile_to.get(one.person_id, [])),
            )
        return [vars(choice) for choice in worked.open_choices]

    def set_disposition_for(
        self, encounter_id: str, person_id: str, disposition: Optional[str] = None, hostile_to: Optional[list[str]] = None
    ) -> OrderOut:
        """Change a combatant's stance mid-fight (a surrender: hostile_to []; a betrayal: hostile_to
        the party): its disposition toward the party and/or whom it is hostile to. Hostility runs
        both ways, so this moves both directions. The campaign's GM only."""
        encounter, _ = self._gm_encounter(encounter_id)
        if disposition is not None and disposition not in STANCES:
            raise _refuse(f"A disposition is friendly, neutral or hostile, not {disposition!r}")
        members = {one.person_id for one in self._members(encounter) if one.person_id}
        if person_id not in members:
            raise _refuse("That character isn't in this encounter")
        change: dict[str, Any] = {}
        if disposition is not None:
            change["disposition"] = disposition
        if hostile_to is not None:
            strangers = [one for one in hostile_to if one not in members]
            if strangers:
                raise _refuse("hostile_to names someone who isn't in this encounter")
            change["hostile_to"] = hostile_to
        choices = self.assign_stances(encounter, {person_id: change})
        order = self.order_for(encounter.id)
        order.open_choices = choices
        return order

    def check_morale_for(self, encounter_id: str, leader_id: Optional[str] = None) -> dict[str, Any]:
        """Test the nerve of everyone in a running fight with cause to lose it (Morale.py): one save
        each, for a cause not tested before in this fight. One who fails stops fighting (neutral,
        hostile to no one), and a fight left with no foe ends. Player characters, those friendly to the
        party and those whose stat block can't be frightened are never tested. The campaign's GM only."""
        encounter, campaign = self._gm_encounter(encounter_id)
        if encounter.status != "running":
            raise _refuse("This encounter isn't running")
        dice = DiceManager.trusted(self.model_registry)
        pack = dice._pack_for(campaign)
        if not pack.get("attack"):
            raise _refuse(f"{pack['system']}'s pack has no attack rules yet")
        rows = [one for one in self._members(encounter) if one.person_id]
        if leader_id is not None and str(leader_id) not in {str(one.person_id) for one in rows}:
            raise _refuse("leader_id names someone who isn't in this encounter")
        system_id = str(dice.system_id_of(campaign))
        people = {str(one.person_id): self._find(PersonManager, one.person_id) for one in rows}
        rows = [
            one if people[str(one.person_id)] is None else self._fill_hit_points(campaign, one, self._sheet(people[str(one.person_id)], system_id)[1])
            for one in rows
        ]
        own = {str(one.person_id): _hostile_of(one) for one in rows}
        records = {str(one.person_id): Morale.record_of(one.morale) for one in rows}
        fighters = {}
        for one in rows:
            person_id, record = str(one.person_id), records[str(one.person_id)]
            gone = record.broke is not None and one.disposition != record.side  # broke, and not drawn back in
            fighters[person_id] = Morale.Nerve(
                person_id, record.side if gone else one.disposition, not one.is_defeated and not gone, one.hp, one.hp_max
            )
        checks: list[dict[str, Any]] = []
        for one in rows:
            person_id = str(one.person_id)
            if one.disposition == "friendly" or getattr(people[person_id], "kind", None) == "pc":
                continue
            fighter, record = fighters[person_id], records[person_id]
            foes = [
                other for other_id, other in fighters.items()
                if other_id != person_id and (hostile_between(own, person_id, other_id) or {fighter.side, other.side} == {"hostile", "friendly"})
            ]
            side = [other for other in fighters.values() if other.side == fighter.side and other not in foes]
            cause = Morale.cause_for(fighter, side, foes, None if leader_id is None else str(leader_id), record.tested)
            if cause is None or Morale.fearless(dice.stat_block_of(person_id, pack)):
                continue
            read = self._save_bonus_of(campaign, pack, person_id, Morale.ABILITY)
            if read is None:
                continue
            scores, proficiency = read
            face = live_draw(int(pack["test"].get("die", 20)))
            bonus = modifier(scores.get(Morale.ABILITY, pack["test"].get("no_sheet_score", 10)))
            total = face + bonus + proficiency
            held = total >= Morale.DC
            after = Morale.Record((*record.held, cause), record.broke, record.side) if held else Morale.Record(record.held, cause, one.disposition)
            self._trusted(CombatantManager).update_trusted(id=one.id, morale=after.text())
            checks.append(
                {
                    "person_id": person_id, "name": one.name, "cause": cause, "dc": Morale.DC, "roll": face, "total": total, "held": held,
                    "steps": [
                        {"step": "save_roll", "value": face},
                        {"step": "save_modifier", "ability": Morale.ABILITY, "value": bonus},
                        *([{"step": "save_proficiency", "value": proficiency}] if proficiency else []),
                        {"step": "dc", "value": Morale.DC},
                    ],
                }
            )
        broke = [one["person_id"] for one in checks if not one["held"]]
        ended = False
        if broke:
            # Hostility runs both ways: those they fought stop counting them a foe too.
            calm: dict[str, dict[str, Any]] = {one: {"disposition": "neutral", "hostile_to": []} for one in broke}
            for person_id, hostile_to in own.items():
                if person_id not in calm and set(hostile_to) & set(broke):
                    calm[person_id] = {"hostile_to": [one for one in hostile_to if one not in broke]}
            self.assign_stances(encounter, calm)
            ended = self._end_if_won(self._trusted(EncounterManager).get(id=encounter.id), had_foes=True)
        return {"encounter_id": str(encounter.id), "checks": checks, "broke": broke, "encounter_ended": ended}

    def _armor_of(self, campaign: Any, pack: dict[str, Any], person_id: str) -> Optional[int]:
        """A combatant's AC as an attack would roll against it (_fighter's own reading), without the
        rest of _fighter's work or its side effects; None when the person is gone."""
        person = self._find(PersonManager, person_id)
        if person is None:
            return None
        scores, resources, _ = self._sheet(person, str(DiceManager.trusted(self.model_registry).system_id_of(campaign)))
        return armor_class(pack, scores, resources.get("armor-class"), self._worn(pack, person_id))

    def _worn(self, pack: dict[str, Any], person_id: str) -> list[dict[str, Any]]:
        """The pack's armor a person carries (the wiki's items_carried, by the pack's names or a story
        item's base_name), worn as carried: armor_class picks the body armor and adds a Shield."""
        from zephyrex.extensions.rpg_scene.WikiItems import carried_by  # type: ignore[import-not-found]

        by_name = {str(one["name"]).casefold(): one for one in pack.get("armor") or []}
        worn = []
        for item in carried_by(self.model_registry, str(env("SYSTEM_ID")), person_id) or []:
            found = by_name.get(str(item.get("name") or "").casefold()) or by_name.get(str(item.get("base_name") or "").casefold())
            if found is not None and found not in worn:
                worn.append(found)
        return worn

    def _save_bonus_of(self, campaign: Any, pack: dict[str, Any], person_id: str, ability: str) -> Optional[tuple[dict[str, float], int]]:
        """A target's ability scores and the Proficiency Bonus its saving throw in ``ability`` adds (0
        unless its sheet, or the stat block it was built from, holds that save): resolve_save()'s
        reading. None when the person is gone."""
        person = self._find(PersonManager, person_id)
        if person is None:
            return None
        dice = DiceManager.trusted(self.model_registry)
        system_id = str(dice.system_id_of(campaign))
        scores, resources, _ = self._sheet(person, system_id)
        block = dice.stat_block_of(person_id, pack)
        proficient = f"{ability}-save" in self._saves_of(person, system_id) or ability in ((block or {}).get("saves") or [])
        return scores, self._proficiency_of(pack, resources) if proficient else 0

    @staticmethod
    def _disadvantage_note(pack: dict[str, Any], why: Optional[str]) -> str:
        """The pack's Disadvantage, said where the roll has it: how many dice and which one is kept."""
        if not why:
            return ""
        rule = (pack.get("test") or {}).get("advantage") or {}
        kept = f": {int(rule['dice'])} d{int(pack['test'].get('die', 20))}, the {rule['disadvantage']} kept" if rule.get("dice") and rule.get("disadvantage") else ""
        return f"; rolled with Disadvantage ({why}){kept}"

    def _multiattack(self, attacks: list[Attack]) -> Optional[tuple[str, list[str], str]]:
        """The Multiattack of the stat block the fighter last read (``self._block``) was built from: its
        action id, the attacks it makes by name, in order, and its summary; None when it has none, its
        text reads no plan, or a group names no attack the fighter holds."""
        block = getattr(self, "_block", None)
        plan = plan_of((block or {}).get("multiattack"), str((block or {}).get("name") or ""))
        made = None if plan is None else sequence(plan, [one.name for one in attacks])
        if plan is None or made is None:
            return None
        return f"{block['slug']}-multiattack", made, multiattack_summary(plan, made)  # type: ignore[index]

    def _distances(self, encounter: Any, everyone: list[Any], person_id: str) -> Optional[dict[str, int]]:
        """How far each other combatant is from this one on the encounter's scene, in feet, by person id;
        None when the encounter has no scene or this combatant no token on it. A combatant without a
        token there (or on another floor) is left out, so its distance isn't checked."""
        scene = self._find(SceneManager, encounter.scene_id) if encounter.scene_id else None
        if scene is None:
            return None
        tokens = list(self._trusted(SceneTokenManager).list(scene_id=scene.id))
        by_id = {token.id: token for token in tokens}

        def token_of(one: Any) -> Any:
            if getattr(one, "scene_token_id", None) and one.scene_token_id in by_id:
                return by_id[one.scene_token_id]
            return next((token for token in tokens if token.person_id == one.person_id), None)

        grid_size = float(scene.grid_size or 0) or 100.0
        grid_distance = float(scene.grid_distance or 0) or 5.0
        mine = next((token_of(one) for one in everyone if one.person_id == person_id), None)
        if mine is None:
            return None
        found: dict[str, int] = {}
        for one in everyone:
            token = token_of(one) if one.person_id and one.person_id != person_id else None
            if token is None or getattr(token, "scene_level_id", None) != getattr(mine, "scene_level_id", None):
                continue
            found[one.person_id] = feet_between(spot_of(mine, grid_size), spot_of(token, grid_size), grid_distance)
        return found

    def _reach_reading(
        self, encounter: Any, pack: dict[str, Any], everyone: list[Any], person_id: str
    ) -> tuple[Optional[dict[str, Any]], Optional[dict[str, int]], bool]:
        """The pack's reach rule, the distances from this combatant (None: unchecked), and whether a
        standing enemy of theirs is close enough to hamper a ranged attack."""
        rule = (pack.get("attack") or {}).get("reach")
        feet = self._distances(encounter, everyone, person_id) if rule else None
        if rule is None or feet is None:
            return None, None, False
        own = {one.person_id: _hostile_of(one) for one in everyone if one.person_id}
        close = any(
            not one.is_defeated and one.person_id in feet and feet[one.person_id] <= int(rule["close_combat"])
            and hostile_between(own, person_id, one.person_id)
            for one in everyone
        )
        return rule, feet, close

    def _ground(self, encounter: Any, everyone: list[Any], person_id: str) -> Optional[dict[str, Any]]:
        """The encounter's scene as an approach moves on it: the mover's token and squares, the other
        combatants' squares on its floor (by person id), every other token's squares there, the grid,
        the scene's size in squares and its walls; None without a scene or a token for the mover."""
        from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneWallManager, _wall  # type: ignore[import-not-found]

        scene = self._find(SceneManager, encounter.scene_id) if encounter.scene_id else None
        if scene is None:
            return None
        tokens = list(self._trusted(SceneTokenManager).list(scene_id=scene.id))
        by_id = {token.id: token for token in tokens}

        def token_of(one: Any) -> Any:
            if getattr(one, "scene_token_id", None) and one.scene_token_id in by_id:
                return by_id[one.scene_token_id]
            return next((token for token in tokens if token.person_id == one.person_id), None)

        grid_size = float(scene.grid_size or 0) or 100.0
        mine = next((token_of(one) for one in everyone if one.person_id == person_id), None)
        if mine is None:
            return None
        level = getattr(mine, "scene_level_id", None)
        others = {}
        for one in everyone:
            token = token_of(one) if one.person_id and one.person_id != person_id else None
            if token is not None and getattr(token, "scene_level_id", None) == level:
                others[one.person_id] = spot_of(token, grid_size)
        beside = [spot_of(token, grid_size) for token in tokens if token.id != mine.id and getattr(token, "scene_level_id", None) == level]
        far = 10**6
        return {
            "scene": scene,
            "token": mine,
            "mover": spot_of(mine, grid_size),
            "targets": others,
            "occupied": occupied_by(beside),
            "grid_size": grid_size,
            "grid_distance": float(scene.grid_distance or 0) or 5.0,
            "columns": math.ceil(float(scene.width) / grid_size) if scene.width else far,
            "rows": math.ceil(float(scene.height) / grid_size) if scene.height else far,
            "walls": [_wall(row) for row in self._trusted(SceneWallManager).list(scene_id=scene.id)],
        }

    def _speed(self, pack: dict[str, Any]) -> Optional[int]:
        """The fighter last read's Speed in feet: its sheet's, else its stat block's walk speed, else the
        pack's default; None for a pack without movement rules."""
        movement = pack.get("movement")
        if not movement:
            return None
        found = (getattr(self, "_resources", None) or {}).get("speed") or (getattr(self, "_block", None) or {}).get("speed")
        try:
            return int(found) if found is not None else int(movement["default_speed"])
        except (TypeError, ValueError):
            return int(movement["default_speed"])

    @staticmethod
    def _approach_on(ground: Optional[dict[str, Any]], speed: Optional[int], target_id: str, reach_ft: Optional[int]) -> Optional[Approach]:
        """The move that brings this combatant's ``reach_ft`` to the target (Approach.py), or the Dash
        toward it; None without a scene, a Speed, a melee reach or any move that gets closer."""
        from zephyrex.extensions.rpg_scene.Vision import blocks_move  # type: ignore[import-not-found]

        if ground is None or speed is None or reach_ft is None or target_id not in ground["targets"]:
            return None
        mover, grid = ground["mover"], ground["grid_size"]
        squares = int(speed // ground["grid_distance"])
        if "walk_walls" not in ground:
            ground["walk_walls"] = _through_doors(ground["walls"])
        walk_walls = ground["walk_walls"]

        def centre(cell: tuple[int, int]) -> tuple[float, float]:
            return ((cell[0] + mover.width / 2) * grid, (cell[1] + mover.height / 2) * grid)

        # One search from the mover per call, to the Dash's limit, shared by every target and reach
        # (Zephyrex RPG's probe198, 2026-12-13: a search per target cost 0.4–0.75 s each, 3.7–5 s a
        # call). Only the walls inside the box the search can cover are checked.
        searched = ground.setdefault("routes", {})
        if squares not in searched:
            limit = 2 * squares
            left, top = (mover.column - limit) * grid, (mover.row - limit) * grid
            right, bottom = (mover.column + mover.width + limit) * grid, (mover.row + mover.height + limit) * grid
            near = [wall for wall in walk_walls if _wall_in_box(wall, left, top, right, bottom)]

            def blocked(here: tuple[int, int], there: tuple[int, int]) -> bool:
                return blocks_move(centre(here), centre(there), near) is not None

            searched[squares] = routes(mover, limit, ground["occupied"], int(ground["columns"]), int(ground["rows"]), blocked)
        # Out of reach this turn, the Dash follows the walking route (Approach.walk), searched up to four
        # Dashes out; each step checks only the walls in the squares it spans.
        if "walls_by_square" not in ground:
            ground["walls_by_square"] = _walls_by_square(walk_walls, float(grid))
        by_square = ground["walls_by_square"]

        def walled(here: tuple[int, int], there: tuple[int, int]) -> bool:
            (ax, ay), (bx, by) = centre(here), centre(there)
            near: dict[str, Any] = {}
            for column in range(math.floor(min(ax, bx) / grid), math.floor(max(ax, bx) / grid) + 1):
                for row in range(math.floor(min(ay, by) / grid), math.floor(max(ay, by) / grid) + 1):
                    for wall in by_square.get((column, row), ()):
                        near[str(wall.id)] = wall
            return bool(near) and blocks_move((ax, ay), (bx, by), list(near.values())) is not None

        return approach(
            mover, ground["targets"][target_id], int(reach_ft), squares, True, ground["occupied"],
            int(ground["columns"]), int(ground["rows"]), ground["grid_distance"], walled,
            found=searched[squares], detour=8 * squares,
        )

    def _action_reach(self, attacks: list[Attack], action_id: str) -> Optional[int]:
        """An action's melee reach in feet: its weapon's, or for a Multiattack the shortest of the
        attacks it makes (all of them melee); None when it isn't (only) a melee attack."""
        multiattack = self._multiattack(attacks)
        if multiattack is not None and action_id == multiattack[0]:
            reaches = [next(one for one in attacks if one.name == name).reach_ft for name in multiattack[1]]
            return None if any(one is None for one in reaches) else min(int(one) for one in reaches)  # type: ignore[arg-type]
        if action_id.startswith("unarmed:"):
            # A grapple or shove reaches as the Unarmed Strike does.
            made = next((one for one in attacks if one.id.startswith("attack:") and one.name == "Unarmed Strike"), None)
            return None if made is None else made.reach_ft
        made = next((one for one in attacks if one.id == action_id), None)
        return None if made is None else made.reach_ft

    @staticmethod
    def _unarmed_of(pack: dict[str, Any], attacks: list[Attack]) -> Optional[Attack]:
        """The fighter's Unarmed Strike attack (the pack's), if it has one."""
        slug = (pack.get("unarmed_strike") or {}).get("slug")
        return next((one for one in attacks if one.id == f"attack:{slug}"), None) if slug else None

    def _maneuvers(self, pack: dict[str, Any], attacks: list[Attack]) -> list[Maneuver]:
        """Its Grapple and Shoves (Maneuvers.py), with its Unarmed Strike's own ability modifier and
        Proficiency Bonus; none without an Unarmed Strike or the pack's options for it."""
        unarmed = self._unarmed_of(pack, attacks)
        if unarmed is None:
            return []
        modifiers = {str(step["ability"]): int(step["value"]) for step in unarmed.steps if step.get("step") == "ability_modifier"}
        proficiency = next((int(step["value"]) for step in unarmed.steps if step.get("step") == "proficiency"), 0)
        return maneuvers_for(pack, modifiers, proficiency)

    def _size_of(self, pack: dict[str, Any], person_id: str) -> Optional[str]:
        """A creature's size from the stat block it was built from; None when none is on record."""
        block = DiceManager.trusted(self.model_registry).stat_block_of(person_id, pack)
        return (block or {}).get("size")

    def _save_bonuses(self, campaign: Any, pack: dict[str, Any], person_id: str, abilities: tuple[str, ...]) -> Optional[dict[str, int]]:
        """A target's total saving-throw bonus in each of ``abilities`` (modifier plus Proficiency Bonus
        when proficient, _save_bonus_of's reading); None when the person is gone."""
        found: dict[str, int] = {}
        for ability in abilities:
            reading = self._save_bonus_of(campaign, pack, person_id, ability)
            if reading is None:
                return None
            scores, proficiency = reading
            found[ability] = modifier(scores.get(ability, pack["test"].get("no_sheet_score", 10))) + int(proficiency)
        return found

    @staticmethod
    def _push_to(ground: Optional[dict[str, Any]], target_id: str, push_ft: int) -> Optional[tuple[int, int]]:
        """Where a shove's push puts the target on the scene (Maneuvers.push_square), or None."""
        from zephyrex.extensions.rpg_scene.Vision import blocks_move  # type: ignore[import-not-found]

        if ground is None or target_id not in ground["targets"]:
            return None
        mover, spot, grid = ground["mover"], ground["targets"][target_id], ground["grid_size"]

        def centre(cell: tuple[int, int]) -> tuple[float, float]:
            return ((cell[0] + spot.width / 2) * grid, (cell[1] + spot.height / 2) * grid)

        return push_square(
            (mover.column, mover.row, mover.width, mover.height), (spot.column, spot.row, spot.width, spot.height),
            max(1, int(push_ft // ground["grid_distance"])), ground["occupied"], int(ground["columns"]), int(ground["rows"]),
            lambda here, there: blocks_move(centre(here), centre(there), ground["walls"]) is not None,
        )

    @staticmethod
    def _weapon_reach(rule: Optional[dict[str, Any]], feet: Optional[dict[str, int]], close: bool, attack: Attack, target_id: str) -> Reached:
        if rule is None or feet is None or target_id not in feet:
            return Reached(True)
        return weapon_reaches(rule, attack.reach_ft, attack.range, feet[target_id], close)

    @staticmethod
    def _spell_reach(rule: Optional[dict[str, Any]], feet: Optional[dict[str, int]], close: bool, spell: SpellAction, target_id: str) -> Reached:
        if rule is None or feet is None or target_id not in feet:
            return Reached(True)
        return spell_reaches(rule, spell.range_ft, spell.kind == "attack", feet[target_id], close)

    @staticmethod
    def _with_mode(pack: dict[str, Any], mode: Optional[str], reason: Optional[str]) -> tuple[Optional[int], Optional[dict[str, Any]]]:
        """The d20 for an attack roll with Advantage or Disadvantage (the pack's dice, the higher or the
        lower kept) and its step; none with neither."""
        rule = pack["test"].get("advantage") or {}
        if mode not in ("advantage", "disadvantage") or not rule.get(mode):
            return None, None
        die = int(pack["test"].get("die", 20))
        rolls = [live_draw(die) for _ in range(int(rule.get("dice", 2)))]
        return (max(rolls) if rule[mode] == "higher" else min(rolls)), {"step": mode, "reason": reason, "rolls": rolls}

    @staticmethod
    def _mode_of(action: "CombatActionOut", target_id: str) -> tuple[Optional[str], Optional[str]]:
        """The mode combat_options gave an action's roll against one target, and why."""
        if target_id in action.advantage:
            return "advantage", action.advantage[target_id]
        if target_id in action.disadvantage:
            return "disadvantage", action.disadvantage[target_id]
        return None, None

    def _conditions_of(self, campaign: Any, person_id: str) -> set[str]:
        """A person's conditions, by name, from their lasting state (Recovery.set_condition); read once
        per person within combat_options."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        cache: Optional[dict[str, set[str]]] = self.__dict__.get("_conditions_cache")
        if cache is not None and person_id in cache:
            return cache[person_id]
        row = Recovery(self.model_registry, campaign).row(person_id)
        found = conditions_named(getattr(row, "conditions", None) if row is not None else None)
        if cache is not None:
            cache[person_id] = found
        return found

    def _skill_bonus(self, campaign: Any, pack: dict[str, Any], person_id: str, slug: str) -> Optional[int]:
        """A person's bonus to a skill check: the skill's ability modifier, and its Proficiency Bonus
        times the pack's multiple for the sheet's rank in it (a stat block's skills are sheet rows too,
        npc_sheet). None when the person or the skill is gone."""
        person = self._find(PersonManager, person_id)
        skill = next((one for one in pack.get("skills") or [] if one.get("slug") == slug), None)
        if person is None or skill is None:
            return None
        system_id = str(DiceManager.trusted(self.model_registry).system_id_of(campaign))
        scores, resources, _ = self._sheet(person, system_id)
        ids = {trait.id for trait in self._system_traits(system_id, person.id) if trait.kind == "skill" and trait.slug == slug and trait.campaign_id is None}
        rank = max((int(row.rank or 0) for row in self._rows_of(person.id) if row.trait_id in ids), default=0)
        times = int(((pack.get("skill_ranks") or {}).get("by_rank") or {}).get(str(rank), 0)) if rank else 0
        score = scores.get(skill["characteristic"], pack["test"].get("no_sheet_score", 10))
        return modifier(score) + times * self._proficiency_of(pack, resources)

    def _grapple_dc(self, encounter: Any, campaign: Any, grappler_id: str) -> Optional[int]:
        """The grapple's escape DC: the grappler's Grapple DC (8 + Strength modifier + Proficiency
        Bonus, Maneuvers.py); None when it has no Unarmed Strike or is gone."""
        try:
            _, _, pack, attacks, _, _ = self._fighter(encounter, campaign, grappler_id)
        except HTTPException:
            return None
        grapple = next((one for one in self._maneuvers(pack, attacks) if one.option == "grapple"), None)
        return None if grapple is None else int(grapple.dc)

    def _end_grapples(self, encounter: Any, campaign: Any, ends: Callable[[Any], bool]) -> list[str]:
        """End the grapples ``ends`` picks among this fight's (combatants.grappled_by): the row is
        cleared and the Grappled condition leaves the grappled one's lasting state. Their person ids."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        released = []
        combatants = self._trusted(CombatantManager)
        for one in combatants.list(encounter_id=encounter.id):
            if not getattr(one, "grappled_by", None) or not one.person_id or not ends(one):
                continue
            combatants.update_trusted(id=one.id, grappled_by=None)
            Recovery(self.model_registry, campaign).set_condition(str(one.person_id), GRAPPLED, False)
            released.append(str(one.person_id))
        return released

    def _grapples_out_of_range(self, encounter: Any, campaign: Any, pack: dict[str, Any]) -> list[str]:
        """End the grapples whose two are now farther apart than the grapple's range (the grappler's
        Unarmed Strike reach; Ending a Grapple): after a push or a move. Dragging isn't modelled, so a
        grappler moving away ends its grapple too. Unchecked off a scene."""
        if not (escape_of(pack) or {}).get("ends_beyond_range"):
            return []
        everyone = self._trusted(CombatantManager).list(encounter_id=encounter.id)
        apart: dict[str, bool] = {}
        for one in everyone:
            grappler = getattr(one, "grappled_by", None)
            if not grappler or not one.person_id:
                continue
            _, feet, _ = self._reach_reading(encounter, pack, everyone, str(grappler))
            distance = (feet or {}).get(str(one.person_id))
            if distance is None:
                continue
            try:
                _, _, _, attacks, _, _ = self._fighter(encounter, campaign, str(grappler))
            except HTTPException:
                continue
            unarmed = self._unarmed_of(pack, attacks)
            apart[str(one.person_id)] = distance > int((unarmed.reach_ft if unarmed is not None else None) or 5)
        return self._end_grapples(encounter, campaign, lambda one: apart.get(str(one.person_id), False))

    def combat_options_for(self, encounter_id: str, body: CombatOptionsRequest) -> CombatOptionsOut:
        """A combatant's legal choices now, from its sheet and the system pack: whether it's its turn
        and its action is free, its reaction, its weapon attacks (and its stat block's Multiattack), and
        the other combatants it may target: on the encounter's scene, those in each action's reach or
        range (Reach.py), with the ones its roll has Disadvantage against. The campaign's GM only."""
        encounter, campaign = self._gm_encounter(encounter_id)
        self._rows_cache: dict[str, list[Any]] = {}  # read only: each person's sheet rows once (_rows_of)
        self._conditions_cache: dict[str, set[str]] = {}  # and their conditions once (_conditions_of)
        combatant, person, pack, attacks, _, cantrips = self._fighter(encounter, campaign, body.person_id)
        mine = self._conditions_of(campaign, body.person_id)
        held_by = getattr(combatant, "grappled_by", None)
        multiattack = self._multiattack(attacks)
        round_now = int(encounter.round or 0)
        everyone = self._trusted(CombatantManager).list(encounter_id=encounter.id)
        own = {one.person_id: _hostile_of(one) for one in everyone if one.person_id}
        targets = []
        for other in everyone:
            if other.id == combatant.id or other.is_defeated or other.person_id is None:
                continue
            who = self._find(PersonManager, other.person_id)
            if who is None:
                continue
            hostile = hostile_between(own, body.person_id, other.person_id)
            targets.append(CombatTargetOut(person_id=who.id, name=other.name or who.name or "", hostile=hostile, hp=other.hp))
        turn = encounter.status == "running" and encounter.current_combatant_id == combatant.id
        ids = [one.person_id for one in targets]
        rule, feet, close = self._reach_reading(encounter, pack, everyone, body.person_id)
        for one in targets:
            one.distance_ft = (feet or {}).get(one.person_id)

        def weapon_out(attack: Attack) -> CombatActionOut:
            reached = {target: self._weapon_reach(rule, feet, close, attack, target) for target in ids}
            return CombatActionOut(
                id=attack.id, kind="attack", resolves="damage", name=attack.name, needs_target=True, summary=attack.summary(),
                targets=[target for target in ids if reached[target].allowed],
                disadvantage={target: str(one.disadvantage) for target, one in reached.items() if one.allowed and one.disadvantage},
            )

        def spell_out(spell: SpellAction) -> CombatActionOut:
            # Healing goes to an ally or themselves (one at 0 hit points too), never only to others.
            offered = (
                [body.person_id] + [other.person_id for other in everyone if other.person_id and other.id != combatant.id]
                if spell.kind == "heal"
                else ids
            )
            reached = {target: self._spell_reach(rule, feet, close, spell, target) for target in offered}
            return CombatActionOut(
                id=spell.id, kind="spell", resolves="heal" if spell.kind == "heal" else "damage", name=spell.name, needs_target=True,
                summary=spell.summary(), slot_levels=spell.slot_levels,
                targets=[target for target in offered if reached[target].allowed],
                disadvantage={target: str(one.disadvantage) for target, one in reached.items() if one.allowed and one.disadvantage},
            )

        weapons = [weapon_out(one) for one in attacks]
        multi: list[CombatActionOut] = []
        if multiattack is not None:
            # Every attack it makes must reach the target.
            named = [next(out for out, one in zip(weapons, attacks) if one.name == name) for name in multiattack[1]]
            multi = [
                CombatActionOut(
                    id=multiattack[0], kind="attack", resolves="damage", name="Multiattack", needs_target=True, summary=multiattack[2],
                    targets=[target for target in ids if all(target in out.targets for out in named)],
                )
            ]
        # A melee attack's targets out of reach that a move first brings closer (Approach.py).
        ground = self._ground(encounter, everyone, body.person_id) if feet is not None and pack.get("movement") else None
        speed = self._speed(pack) if ground is not None else None
        if speed is not None:
            # Grappled: Speed 0, no approach; Prone: half its Speed goes to standing first.
            stance = footing(pack, mine, speed)
            speed = stance.feet if stance.held is None and stance.feet > 0 else None
        closer: dict[tuple[str, int], bool] = {}

        def approachable(out: CombatActionOut, reach_ft: Optional[int], thrown: bool = False) -> list[str]:
            if ground is None or reach_ft is None:
                return []
            found = []
            for target in ids:
                if target not in ground["targets"]:
                    continue
                # In its targets: only a thrown melee weapon's, beyond its reach, so a stab can close in
                # (Zephyrex RPG's scen298, 2026-12-19: a Dagger "stab" at 25 feet was thrown at Disadvantage).
                at = (feet or {}).get(target)
                if target in out.targets and not (thrown and at is not None and at > int(reach_ft)):
                    continue
                key = (target, int(reach_ft))
                if key not in closer:
                    closer[key] = self._approach_on(ground, speed, target, reach_ft) is not None
                if closer[key]:
                    found.append(target)
            return found

        for out, one in zip(weapons, attacks):
            out.approach_targets = approachable(out, one.reach_ft, thrown=one.range is not None)
        for out in multi:
            out.approach_targets = approachable(out, self._action_reach(attacks, out.id))
        # Each attack roll's Advantage or Disadvantage by target: the reasons reach gave, and both sides'
        # conditions (Prone, Grappled), from where the roll is made (an approach ends within reach).
        notes: dict[tuple[str, str], str] = {}

        def moded(out: CombatActionOut, reach_ft: Optional[int]) -> None:
            for target in out.targets + out.approach_targets:
                at = (feet or {}).get(target) if target in out.targets else reach_ft
                made = attack_mode(
                    pack, mine, self._conditions_of(campaign, target), at, held_by, target, disadvantage=out.disadvantage.get(target)
                )
                out.disadvantage.pop(target, None)
                if made.mode == "disadvantage":
                    out.disadvantage[target] = str(made.reason())
                elif made.mode == "advantage":
                    out.advantage[target] = str(made.reason())
                notes[(out.id, target)] = made.note(pack)

        for out, one in zip(weapons, attacks):
            moded(out, one.reach_ft)
        for out in multi:
            moded(out, self._action_reach(attacks, out.id))
        # What each attack roll can bring, by target, before it is rolled (Zephyrex RPG, 2026-12-13: the
        # operator wants every roll's possible outcomes in its details, and pages never know the edition).
        armor: dict[str, Optional[int]] = {}

        def armor_of(target: str) -> Optional[int]:
            if target not in armor:
                armor[target] = self._armor_of(campaign, pack, target)
            return armor[target]

        def outcomes(out: CombatActionOut, reckon: Callable[[int], Outcome]) -> None:
            for target in out.targets + out.approach_targets:
                ac = armor_of(target)
                if ac is None:
                    continue
                made = reckon(ac)
                hit_at = made.hit_at + notes.get((out.id, target), self._disadvantage_note(pack, out.disadvantage.get(target)))
                out.outcomes[target] = AttackOutcomeOut(**{**made.as_dict(), "hit_at": hit_at})

        def saves(out: CombatActionOut, spell: SpellAction) -> None:
            for target in out.targets:
                bonus = self._save_bonus_of(campaign, pack, target, str(spell.save_ability or ""))
                if bonus is None:
                    continue
                out.outcomes[target] = AttackOutcomeOut(**save_outcome_of(pack, spell, *bonus).as_dict())

        for out, one in zip(weapons, attacks):
            outcomes(out, lambda ac, one=one: outcome_of(pack, one, ac))
        if multiattack is not None:
            made_by = [next(one for one in attacks if one.name == name) for name in multiattack[1]]
            for out in multi:
                outcomes(out, lambda ac: outcome_of_many(pack, made_by, ac))
        spelled = [spell_out(one) for one in cantrips]
        for out, spell in zip(spelled, cantrips):
            if spell.kind == "attack" and spell.attack is not None:
                moded(out, None)
                outcomes(out, lambda ac, made=spell.attack: outcome_of(pack, made, ac))
            elif spell.kind == "save" and spell.save_ability:
                saves(out, spell)
        # Unarmed Strike's Grapple and Shoves (Zephyrex RPG, scen200: a trip had no action to resolve as):
        # the Unarmed Strike's targets and approach targets, less any more than a size larger, and for a
        # push on a scene, those with a free square straight behind them.
        unarmed = self._unarmed_of(pack, attacks)
        unarmed_out = next((out for out, one in zip(weapons, attacks) if unarmed is not None and one.id == unarmed.id), None)
        handled: list[CombatActionOut] = []
        sizes: dict[str, Optional[str]] = {}
        read_bonuses: dict[tuple[str, tuple[str, ...]], Optional[dict[str, int]]] = {}

        def size_of(person_id: str) -> Optional[str]:
            if person_id not in sizes:
                sizes[person_id] = self._size_of(pack, person_id)
            return sizes[person_id]

        for maneuver in self._maneuvers(pack, attacks) if unarmed_out is not None else []:
            fits = {
                target: size_allows(pack, size_of(body.person_id), size_of(target), maneuver.larger_by_at_most)
                for target in unarmed_out.targets + unarmed_out.approach_targets  # type: ignore[union-attr]
            }
            reached = [target for target in unarmed_out.targets if fits[target] is not False]  # type: ignore[union-attr]
            if maneuver.effect == "push" and ground is not None:
                reached = [target for target in reached if self._push_to(ground, target, maneuver.push_ft) is not None]
            out = CombatActionOut(
                id=maneuver.id, kind="unarmed", name=maneuver.name, needs_target=True, summary=maneuver.summary(), targets=reached,
                approach_targets=[target for target in unarmed_out.approach_targets if fits[target] is not False],  # type: ignore[union-attr]
            )
            for target in out.targets + out.approach_targets:
                key = (target, maneuver.saves)
                if key not in read_bonuses:  # the three share one reading per target (probe198's lesson)
                    read_bonuses[key] = self._save_bonuses(campaign, pack, target, maneuver.saves)
                bonuses = read_bonuses[key]
                if bonuses is None:
                    continue
                note = "a size isn't on record, so the one-size limit isn't checked" if fits[target] is None else None
                out.outcomes[target] = AttackOutcomeOut(**maneuver_outcome_of(pack, maneuver, bonuses, note).as_dict())
            handled.append(out)
        # Escaping a grapple (Ending a Grapple): its action, the better of the pack's skill checks
        # against the grappler's escape DC. Only with a grappler on record in this fight.
        escape = escape_of(pack)
        if escape and GRAPPLED in mine and held_by:
            dc = self._grapple_dc(encounter, campaign, str(held_by))
            bonuses = {slug: self._skill_bonus(campaign, pack, body.person_id, slug) for slug in escape.get("checks") or []}
            bonuses = {slug: bonus for slug, bonus in bonuses.items() if bonus is not None}
            if dc is not None and bonuses:
                names = {one["slug"]: one["name"] for one in pack.get("skills") or []}
                best = max(bonuses, key=lambda slug: bonuses[slug])  # first on a tie
                checks = " or ".join(names.get(slug, slug) for slug in bonuses)
                out = CombatActionOut(
                    id="unarmed:escape", kind="unarmed", name="Escape the grapple", needs_target=False,
                    summary=f"{checks} check, its better, against DC {dc} (the grapple's escape DC); on a success, no longer Grappled",
                    targets=[str(held_by)],
                )
                out.outcomes[str(held_by)] = AttackOutcomeOut(
                    hit_at=f"DC {dc} {names.get(best, best)} check: escapes on a total of {dc} or more ({bonuses[best]:+d}: a d20 of {dc - bonuses[best]} or more)",
                    on_hit="On a success: no longer Grappled", on_miss="On a failure: still Grappled", save_dc=dc,
                )
                handled.append(out)
        del self._rows_cache  # a caller that goes on to write (take_combat_action after a move) reads fresh
        del self._conditions_cache
        return CombatOptionsOut(
            encounter_id=encounter.id,
            person_id=body.person_id,
            turn=turn,
            action_available=turn and combatant.action_round != round_now,
            reaction=ReactionOut(available=encounter.status == "running" and combatant.reaction_round != round_now),
            actions=multi + weapons + handled + spelled,
            targets=targets,
            reach="checked" if feet is not None else "unchecked",
            hp=combatant.hp,
            hp_max=combatant.hp_max,
        )

    def _provoke(self, encounter: Any, combatant: Any, target: Any, person_id: str) -> bool:
        """An attack, harmful spell or maneuver on someone who wasn't an enemy makes the two enemies,
        both ways; True when it did."""
        mine, theirs = _hostile_of(combatant), _hostile_of(target)
        if not target.person_id or target.person_id == person_id or hostile_between(
            {person_id: mine, str(target.person_id): theirs}, person_id, str(target.person_id)
        ):
            return False
        self.assign_stances(encounter, {person_id: {"hostile_to": sorted({*mine, str(target.person_id)})}})
        return True

    def _take_maneuver(
        self, encounter: Any, campaign: Any, body: CombatActionRequest, action: CombatActionOut, moved: Optional[MovedOut]
    ) -> CombatActionResultOut:
        """A grapple or shove (Maneuvers.py): the target's save against the DC, the one it chooses; on a
        failure the condition is written to its lasting state (as set_condition does), or its token is
        pushed straight away. Uses the action (or the reaction), and counts as a hostile act."""
        from zephyrex.extensions.rpg_combat.Recovery import Recovery

        combatant, _, pack, attacks, _, _ = self._fighter(encounter, campaign, body.person_id)
        maneuver = next(one for one in self._maneuvers(pack, attacks) if one.id == action.id)
        target, target_person, _, _, target_ac, _ = self._fighter(encounter, campaign, body.target_ids[0])
        made = resolve_maneuver(pack, maneuver, self._save_bonuses(campaign, pack, str(target_person.id), maneuver.saves) or {}, live_draw)
        condition: Optional[str] = None
        pushed: Optional[list[int]] = None
        if not made.saved and maneuver.effect == "push":
            everyone = self._trusted(CombatantManager).list(encounter_id=encounter.id)
            ground = self._ground(encounter, everyone, body.person_id)
            cell = self._push_to(ground, str(target.person_id), maneuver.push_ft)
            token = None
            if ground is not None and cell is not None:
                tokens = list(self._trusted(SceneTokenManager).list(scene_id=ground["scene"].id))
                token = next((one for one in tokens if getattr(target, "scene_token_id", None) and one.id == target.scene_token_id), None) or next(
                    (one for one in tokens if one.person_id == target.person_id), None
                )
            if ground is not None and token is not None and cell is not None:
                grid = ground["grid_size"]
                moved_token = self._trusted(SceneTokenManager).update(id=token.id, x=cell[0] * grid, y=cell[1] * grid)
                SceneManager(requester_id=str(self.requester.id), model_registry=self.model_registry).sync_location(moved_token, ground["scene"])
                pushed = [cell[0], cell[1]]
                made.steps.append({"step": "push", "to": pushed, "feet": maneuver.push_ft})
            else:
                made.steps.append({"step": "push", "to": None, "reason": "no scene token to move, or no free square straight away"})
        elif not made.saved:
            Recovery(self.model_registry, campaign).set_condition(str(target.person_id), maneuver.effect)
            condition = maneuver.effect
            if maneuver.effect == GRAPPLED:
                # Who holds it, for this fight: its attacks at anyone else, and its escape DC.
                self._trusted(CombatantManager).update_trusted(id=target.id, grappled_by=body.person_id)
        released = self._grapples_out_of_range(encounter, campaign, pack) if pushed is not None else []
        round_now = int(encounter.round or 0)
        self._trusted(CombatantManager).update_trusted(
            id=combatant.id, **({"reaction_round": round_now} if body.use_reaction else {"action_round": round_now})
        )
        self._trusted(EncounterManager).update_trusted(id=encounter.id, last_hostile_round=round_now)
        provoked = self._provoke(encounter, combatant, target, body.person_id)
        return CombatActionResultOut(
            encounter_id=encounter.id, person_id=body.person_id, action_id=action.id, name=action.name, target_id=body.target_ids[0],
            hit=not made.saved, critical=False, roll=made.roll, total=made.total, target_ac=target_ac, damage=0,
            target_hp=target.hp, target_defeated=bool(target.is_defeated), save_ability=made.ability, save_dc=maneuver.dc,
            saved=made.saved, condition=condition, pushed_to=pushed, provoked=provoked, moved=moved, steps=made.steps, released=released,
        )

    def _take_escape(self, encounter: Any, campaign: Any, body: CombatActionRequest, action: CombatActionOut) -> CombatActionResultOut:
        """Escaping a grapple (Ending a Grapple): the better of the pack's skill checks (Athletics or
        Acrobatics) against the grappler's escape DC; on a success the grapple ends (grappled_by and the
        Grappled condition). Uses the action (or the reaction, as combat_options allows)."""
        combatant, _, pack, _, _, _ = self._fighter(encounter, campaign, body.person_id)
        grappler = str(combatant.grappled_by)
        dc = int(action.outcomes[grappler].save_dc or 0)
        names = {one["slug"]: one["name"] for one in pack.get("skills") or []}
        bonuses = {slug: self._skill_bonus(campaign, pack, body.person_id, slug) for slug in (escape_of(pack) or {}).get("checks") or []}
        bonuses = {slug: bonus for slug, bonus in bonuses.items() if bonus is not None}
        best = max(bonuses, key=lambda slug: bonuses[slug])
        roll = live_draw(int(pack["test"].get("die", 20)))
        total = roll + bonuses[best]
        escaped = total >= dc
        released = self._end_grapples(encounter, campaign, lambda one: one.id == combatant.id) if escaped else []
        round_now = int(encounter.round or 0)
        self._trusted(CombatantManager).update_trusted(
            id=combatant.id, **({"reaction_round": round_now} if body.use_reaction else {"action_round": round_now})
        )
        grappler_row = next((one for one in self._trusted(CombatantManager).list(encounter_id=encounter.id) if one.person_id == grappler), None)
        step = {"step": "escape", "check": best, "roll": roll, "bonus": bonuses[best], "total": total, "dc": dc, "escaped": escaped}
        return CombatActionResultOut(
            encounter_id=encounter.id, person_id=body.person_id, action_id=action.id, name=action.name, target_id=grappler,
            hit=escaped, critical=False, roll=roll, total=total, target_ac=None, damage=0,
            target_hp=getattr(grappler_row, "hp", None), target_defeated=bool(getattr(grappler_row, "is_defeated", False)),
            save_ability=names.get(best, best), save_dc=dc, ended_condition=GRAPPLED if escaped else None, released=released, steps=[step],
        )

    def _approach_move(
        self, encounter: Any, campaign: Any, person_id: str, action_id: str, target_id: str
    ) -> tuple[MovedOut, Optional[CombatActionResultOut]]:
        """Move this combatant toward the target for an approach (Approach.py): its token moves, and its
        place in the wiki follows. When the move reaches, the attack follows (the caller resolves it);
        otherwise it took the Dash: its action is spent, the fight is still on, and the result says so."""
        combatant, _, pack, attacks, _, _ = self._fighter(encounter, campaign, person_id)
        everyone = self._trusted(CombatantManager).list(encounter_id=encounter.id)
        ground = self._ground(encounter, everyone, person_id)
        speed = self._speed(pack)
        stance = footing(pack, self._conditions_of(campaign, person_id), speed) if speed is not None else None
        if stance is not None and (stance.held is not None or stance.feet <= 0):
            raise _refuse(f"This combatant can't move: {stance.held or 'no Speed left'}")
        made = self._approach_on(ground, stance.feet if stance is not None else None, target_id, self._action_reach(attacks, action_id))
        if ground is None or made is None:
            raise _refuse("No move brings this combatant any closer to that target")
        if stance is not None and stance.stands:
            # Prone: it stands first, spending half its Speed (the move above had only the rest).
            from zephyrex.extensions.rpg_combat.Recovery import Recovery

            Recovery(self.model_registry, campaign).set_condition(person_id, "Prone", False)
        end = made.path[-1]
        grid = ground["grid_size"]
        # The closed doors its path crosses, opened as it goes (the scene's walls: everyone sees them open).
        from zephyrex.extensions.rpg_scene.BLL_RPGScene import SceneWallManager  # type: ignore[import-not-found]
        from zephyrex.extensions.rpg_scene.Vision import blocks_move  # type: ignore[import-not-found]

        mover = ground["mover"]
        shut = [wall for wall in ground["walls"] if wall.door_type != "none" and wall.door_state == "closed"]
        opened: list[str] = []
        for here, there in zip(made.path, made.path[1:]):
            a = ((here[0] + mover.width / 2) * grid, (here[1] + mover.height / 2) * grid)
            b = ((there[0] + mover.width / 2) * grid, (there[1] + mover.height / 2) * grid)
            for wall in shut:
                if str(wall.id) not in opened and blocks_move(a, b, [wall]) is not None:
                    opened.append(str(wall.id))
        for wall_id in opened:
            self._trusted(SceneWallManager).update(id=wall_id, door_state="open")
        token = self._trusted(SceneTokenManager).update(id=ground["token"].id, x=end[0] * grid, y=end[1] * grid)
        SceneManager(requester_id=str(self.requester.id), model_registry=self.model_registry).sync_location(token, ground["scene"])
        start = made.path[0]
        moved = MovedOut(
            start=[start[0], start[1]], end=[end[0], end[1]], squares=made.squares,
            feet=int(round(made.squares * ground["grid_distance"])), dashed=made.dashed, distance_ft=made.distance_ft, reached=made.reached,
            stood_up=bool(stance is not None and stance.stands), opened=opened,
        )
        # A grappler that moved away lets go (dragging isn't modelled).
        self._grapples_out_of_range(encounter, campaign, pack)
        if not made.dashed:
            return moved, None
        round_now = int(encounter.round or 0)
        self._trusted(CombatantManager).update_trusted(id=combatant.id, action_round=round_now)
        self._trusted(EncounterManager).update_trusted(id=encounter.id, last_hostile_round=round_now)
        target, _, _, _, target_ac, _ = self._fighter(encounter, campaign, target_id)
        step = {"step": "dash", "squares": made.squares, "feet": moved.feet, "distance_ft": made.distance_ft, "reached": made.reached}
        return moved, CombatActionResultOut(
            encounter_id=encounter.id, person_id=person_id, action_id=action_id, name="Dash", target_id=target_id,
            hit=False, critical=False, roll=0, total=0, target_ac=target_ac, damage=0, target_hp=target.hp,
            target_defeated=bool(target.is_defeated), moved=moved, steps=[step],
        )

    def take_combat_action_for(self, encounter_id: str, body: CombatActionRequest) -> CombatActionResultOut:
        """Resolve one of combat_options' actions by the pack's rules, on the server: an attack roll
        against the target's AC and, on a hit, the damage taken from its hit points (at 0 it's
        defeated). Refused when the choice isn't one combat_options offers now. The GM only."""
        encounter, campaign = self._gm_encounter(encounter_id)
        options = self.combat_options_for(encounter_id, CombatOptionsRequest(person_id=body.person_id))
        action = next((one for one in options.actions if one.id == body.action_id), None)
        if action is None:
            raise _refuse("That isn't one of this combatant's actions now; combat_options lists them")
        if body.use_reaction:
            if not options.reaction.available:
                raise _refuse("Its reaction is already used this round")
        elif not options.action_available:
            raise _refuse("It isn't this combatant's turn, or its action is already taken this round")
        if action.id == "unarmed:escape":
            return self._take_escape(encounter, campaign, body, action)
        if action.slot_levels:
            slot = body.slot_level if body.slot_level is not None else action.slot_levels[0]
            if slot not in action.slot_levels:
                raise _refuse(f"{action.name} can be cast now with a slot of level {', '.join(str(one) for one in action.slot_levels)}")
        elif body.slot_level is not None:
            raise _refuse("A weapon attack or a cantrip takes no spell slot")
        else:
            slot = None
        moved: Optional[MovedOut] = None
        if body.approach and len(body.target_ids) == 1 and (body.target_ids[0] not in action.targets or body.target_ids[0] in action.approach_targets):
            if body.use_reaction:
                raise _refuse("An approach moves on the combatant's own turn, not as a reaction")
            if body.target_ids[0] not in action.approach_targets:
                raise _refuse("That target isn't one of the action's approach_targets; combat_options lists them")
            moved, dashed = self._approach_move(encounter, campaign, body.person_id, action.id, body.target_ids[0])
            if dashed is not None:
                return dashed
            options = self.combat_options_for(encounter_id, CombatOptionsRequest(person_id=body.person_id))
            action = next(one for one in options.actions if one.id == body.action_id)
        if len(body.target_ids) != 1 or body.target_ids[0] not in action.targets:
            raise _refuse("Name one target from the action's targets")
        if action.kind == "unarmed":
            return self._take_maneuver(encounter, campaign, body, action, moved)
        combatant, _, pack, attacks, _, cantrips = self._fighter(encounter, campaign, body.person_id)
        reading = dict(self._slot_reading)
        multiattack = self._multiattack(attacks)
        target, target_person, _, _, target_ac, _ = self._fighter(encounter, campaign, body.target_ids[0])
        spell = next((one for one in cantrips if one.id == body.action_id), None)
        if spell is not None and slot is not None:
            self._spend_slot(campaign, body.person_id, slot, reading)
        save = None
        provoked = False
        outcome = None
        healed: Optional[int] = None
        heal_roll: Optional[dict[str, Any]] = None
        dealt: Optional[int] = None
        dealt_roll: Optional[dict[str, Any]] = None
        strikes: list[dict[str, Any]] = []
        if spell is not None and spell.kind == "heal":
            healed, heal_roll = resolve_heal(spell, live_draw, slot)
        elif spell is not None and spell.kind == "damage":
            # Never misses (Magic Missile): every strike's damage, no attack roll and no save.
            dealt, dealt_roll = resolve_damage(spell, live_draw, slot)
        elif spell is not None and spell.kind == "save":
            # The target's saving throw against the caster's DC: their ability scores off their sheet,
            # and their Proficiency Bonus when the sheet holds that saving throw (rpg_traits 008).
            # A creature built from a stat block is proficient in the block's saving throws too.
            target_scores, proficiency = self._save_bonus_of(campaign, pack, target_person.id, str(spell.save_ability or ""))  # type: ignore[misc]
            save = resolve_save(pack, spell, target_scores, live_draw, slot, proficiency)
        elif multiattack is not None and body.action_id == multiattack[0]:
            # Its Multiattack: each attack in turn against the one target, until it falls.
            left = target.hp
            rule, feet, close = self._reach_reading(encounter, pack, self._trusted(CombatantManager).list(encounter_id=encounter.id), body.person_id)
            # Each strike's own reach, and both sides' conditions (Prone, Grappled), set its d20.
            mine, theirs = self._conditions_of(campaign, body.person_id), self._conditions_of(campaign, body.target_ids[0])
            for name in multiattack[1]:
                made = next(one for one in attacks if one.name == name)
                mode = attack_mode(
                    pack, mine, theirs, (feet or {}).get(body.target_ids[0]), getattr(combatant, "grappled_by", None), body.target_ids[0],
                    disadvantage=self._weapon_reach(rule, feet, close, made, body.target_ids[0]).disadvantage,
                )
                face, hampered = self._with_mode(pack, mode.mode, mode.reason())
                struck = resolve(pack, made, target_ac, live_draw, natural=face)
                if hampered is not None:
                    struck.steps.insert(0, hampered)
                outcome = outcome or struck
                strikes.append({"name": name, **{key: value for key, value in struck.as_dict().items() if key not in ("attack", "target_ac")}})
                if left is not None and left - sum(one["damage"] for one in strikes) <= 0:
                    break
        else:
            attack = spell.attack if spell is not None and spell.attack is not None else next(one for one in attacks if one.id == body.action_id)
            if spell is not None and slot is not None:
                attack = Attack(**{**vars(attack), "damage": spell.at(slot)})
            face, hampered = self._with_mode(pack, *self._mode_of(action, body.target_ids[0]))
            outcome = resolve(pack, attack, target_ac, live_draw, natural=face)
            if hampered is not None:
                outcome.steps.insert(0, hampered)
        if dealt is not None:
            hit, damage = dealt > 0, dealt
        elif strikes:
            hit, damage = any(one["hit"] for one in strikes), sum(one["damage"] for one in strikes)
        else:
            hit = (healed or 0) > 0 if healed is not None else (save.damage > 0 if save is not None else bool(outcome and outcome.hit))
            damage = 0 if healed is not None else (save.damage if save is not None else (outcome.damage if outcome else 0))
        round_now = int(encounter.round or 0)
        combatants = self._trusted(CombatantManager)
        combatants.update_trusted(id=combatant.id, **({"reaction_round": round_now} if body.use_reaction else {"action_round": round_now}))
        if healed is None:
            # An attack or a harmful spell, hit or miss: the fight is still on (Zephyrex RPG, 2026-12-07:
            # a fight's end read from its story lines ended fights early; quiet_rounds is the mechanics').
            self._trusted(EncounterManager).update_trusted(id=encounter.id, last_hostile_round=round_now)
            # Attacking someone who wasn't an enemy makes the two enemies, both ways (Zephyrex RPG,
            # scen199: a neutral NPC stabbed by a player character was never offered them as a hostile
            # target, so it never fought back).
            provoked = self._provoke(encounter, combatant, target, body.person_id)
        hp = target.hp
        defeated = bool(target.is_defeated)
        dropped = 0
        if healed is not None and hp is not None:
            # Healing: back up to the maximum at most; one at 0 is up again (no longer defeated).
            was = int(hp)
            hp = min(int(target.hp_max if target.hp_max is not None else hp + healed), hp + healed)
            # Restored, not rolled (Zephyrex RPG's scen301, 2026-12-19: "10 HP restored" when 3 could be).
            healed = max(0, hp - was)
            defeated = hp == 0
            combatants.update_trusted(id=target.id, hp=hp, is_defeated=defeated)
            if target.person_id:
                from zephyrex.extensions.rpg_combat.Recovery import Recovery

                Recovery(self.model_registry, campaign).set_hp(str(target.person_id), hp)
        elif hit and hp is not None:
            hp = max(0, hp - damage)
            defeated = hp == 0
            combatants.update_trusted(id=target.id, hp=hp, is_defeated=defeated)
            if target.person_id:
                # The hit outlasts the fight (Recovery: a character at 0 has the pack's at-zero condition).
                from zephyrex.extensions.rpg_combat.Recovery import Recovery

                Recovery(self.model_registry, campaign).set_hp(str(target.person_id), hp)
            if defeated and not target.is_defeated and encounter.scene_id and target.person_id:
                # Loot from the fallen: what they carried lies where they fell, on the map and in Loot.
                from zephyrex.extensions.rpg_scene.BLL_RPGScene import drop_where_fallen

                dropped = drop_where_fallen(self.model_registry, str(target.person_id), str(encounter.scene_id))
        # A grappler that falls (0 hit points: Incapacitated) lets go; one that falls held is let go too.
        released = (
            self._end_grapples(encounter, campaign, lambda one: str(one.grappled_by) == str(target.person_id) or one.id == target.id)
            if defeated and target.person_id
            else []
        )
        # The last enemy down ends the fight (the VTT's mechanics decide it, not the narrator).
        ended = defeated and self._end_if_won(self._trusted(EncounterManager).get(id=encounter.id))
        return CombatActionResultOut(
            encounter_id=encounter.id,
            person_id=body.person_id,
            action_id=action.id,
            name=action.name,
            target_id=body.target_ids[0],
            hit=hit,
            critical=any(one["critical"] for one in strikes) if strikes else bool(outcome and outcome.critical),
            strikes=strikes,
            roll=save.roll if save is not None else (outcome.roll if outcome is not None else 0),
            natural_roll=None if outcome is None or outcome.roll not in (1, int(pack["test"].get("die", 20))) else outcome.roll,
            total=save.total if save is not None else (outcome.total if outcome is not None else 0),
            target_ac=target_ac,
            damage=damage,
            damage_roll=heal_roll if healed is not None else (
                dealt_roll if dealt is not None else (save.damage_roll if save is not None else outcome.damage_roll)  # type: ignore[union-attr]
            ),
            slot_level=slot,
            healed=healed,
            save_ability=spell.save_ability if save is not None and spell is not None else None,
            save_dc=spell.dc if save is not None and spell is not None else None,
            saved=save.saved if save is not None else None,
            target_hp=hp,
            target_defeated=defeated,
            dropped=dropped,
            encounter_ended=ended,
            provoked=provoked,
            released=released,
            moved=moved,
            steps=(
                spell.steps
                if (healed is not None or dealt is not None) and spell is not None
                else (save.steps if save is not None else outcome.steps)  # type: ignore[union-attr]
            ),
        )

    @custom_route(
        method="POST",
        path="/{encounter_id}/options",
        input_model=CombatOptionsEnvelope,
        output_model=CombatOptionsResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="A combatant's legal choices now: its turn, reaction, attacks and targets (the campaign's GM)",
    )
    def options_route(self, encounter_id: str, body: CombatOptionsEnvelope) -> CombatOptionsResultEnvelope:
        return CombatOptionsResultEnvelope(combat_options=self.combat_options_for(encounter_id, body.combat_options))

    @custom_route(
        method="POST",
        path="/{encounter_id}/action",
        input_model=CombatActionEnvelope,
        output_model=CombatActionResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="Take one of combat_options' actions, resolved by the pack's rules on the server (the campaign's GM)",
    )
    def action_route(self, encounter_id: str, body: CombatActionEnvelope) -> CombatActionResultEnvelope:
        return CombatActionResultEnvelope(combat_action=self.take_combat_action_for(encounter_id, body.combat_action))

    @custom_route(
        method="GET",
        path="/{encounter_id}/order",
        output_model=OrderEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="An encounter in initiative order, as the requester may see it",
    )
    def order_route(self, encounter_id: str) -> OrderEnvelope:
        return OrderEnvelope(encounter=self.order_for(encounter_id))

    @custom_route(
        method="POST",
        path="/{encounter_id}/initiative",
        input_model=RollEnvelope,
        output_model=OrderEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="Roll initiative under the campaign's pack (the campaign's GM)",
    )
    def initiative_route(self, encounter_id: str, body: RollEnvelope) -> OrderEnvelope:
        return OrderEnvelope(encounter=self.roll_initiative_for(encounter_id, body.roll))

    @custom_route(
        method="POST",
        path="/{encounter_id}/start",
        input_model=ControlEnvelope,
        output_model=OrderEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="Start an encounter: round 1, the first in the order to act (the campaign's GM)",
    )
    def start_route(self, encounter_id: str, body: ControlEnvelope) -> OrderEnvelope:
        return OrderEnvelope(encounter=self.start_for(encounter_id))

    @custom_route(
        method="POST",
        path="/{encounter_id}/next",
        input_model=ControlEnvelope,
        output_model=OrderEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="Pass the turn; after the last combatant a new round begins (the campaign's GM)",
    )
    def next_route(self, encounter_id: str, body: ControlEnvelope) -> OrderEnvelope:
        return OrderEnvelope(encounter=self.next_turn_for(encounter_id))

    @custom_route(
        method="POST",
        path="/{encounter_id}/end",
        input_model=ControlEnvelope,
        output_model=OrderEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="End an encounter (the campaign's GM)",
    )
    def end_route(self, encounter_id: str, body: ControlEnvelope) -> OrderEnvelope:
        return OrderEnvelope(encounter=self.end_for(encounter_id))

    @custom_route(
        method="POST",
        path="/current",
        input_model=CurrentEnvelope,
        output_model=CurrentOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Combat",),
        summary="A campaign's fight in progress, in initiative order, or none",
    )
    def current_route(self, body: CurrentEnvelope) -> CurrentOut:
        return CurrentOut(encounter=self.current_for(body.current.campaign_id))


class CombatantManager(_Combat, AbstractBLLManager, RouterMixin):
    """An encounter's combatants: the campaign's GM adds, edits and removes them."""

    _model = CombatantModel

    def create(self, **kwargs: Any) -> Any:
        encounter = self._find(EncounterManager, kwargs.get("encounter_id"))
        campaign = None if encounter is None else self._campaign_of(encounter)
        if encounter is None or not self._is_gm(campaign):
            raise _not_found("EncounterModel")
        person = self._find(PersonManager, kwargs.get("person_id"))
        if kwargs.get("person_id") is not None and (person is None or person.campaign_id != campaign.id):
            raise _refuse("That character isn't in this campaign")
        token = self._find(SceneTokenManager, kwargs.get("scene_token_id"))
        if kwargs.get("scene_token_id") is not None and (token is None or token.scene_id != encounter.scene_id):
            raise _refuse("That token isn't on this encounter's scene")
        if not kwargs.get("name"):
            kwargs["name"] = (person.name if person is not None else None) or (token.name if token is not None else None)
        if not kwargs.get("name"):
            raise _refuse("Name the combatant, or give the character it is")
        return super().create(**kwargs)


class CharacterStateManager(_Combat, AbstractBLLManager, RouterMixin):
    """Characters' lasting state: read by the campaign's GM and the character's own player; written
    by the GM (and by rest, use_item and combat, through Recovery.py)."""

    _model = CharacterStateModel

    def _guard(self, person_id: Optional[str]) -> None:
        if str(self.requester.id) in {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}:
            return  # the server's own writes (Recovery.py, after its own GM check)
        person = self._find(PersonManager, person_id)
        campaign = None if person is None else self._find(CampaignManager, getattr(person, "campaign_id", None))
        if person is None or not self._is_gm(campaign):
            raise _not_found("PersonModel")

    def create(self, **kwargs: Any) -> Any:
        self._guard(kwargs.get("person_id"))
        return super().create(**kwargs)

    def update(self, id: str, **kwargs: Any) -> Any:
        row = self._find(CharacterStateManager, id)
        if row is None:
            raise _not_found("CharacterStateModel")
        self._guard(row.person_id)
        return super().update(id=id, **kwargs)

    def delete(self, id: str) -> Any:
        row = self._find(CharacterStateManager, id)
        if row is None:
            raise _not_found("CharacterStateModel")
        self._guard(row.person_id)
        return super().delete(id=id)


EncounterModel.Manager = EncounterManager
CombatantModel.Manager = CombatantManager
CharacterStateModel.Manager = CharacterStateManager

# Live rooms (server-framework `rooms`; inert when the app doesn't load it): an encounter and its
# combatants change in the encounter's room; an encounter is also news in its campaign's room (a
# fight started, ended), so a play screen hears of a new one. Changes carry no record data, so a
# hidden combatant never leaks: viewers refetch the order, which decides what each may see.
room_of(
    EncounterManager,
    lambda one: [("encounter", one.id)] + ([("campaign", one.campaign_id)] if one.campaign_id else []),
)
room_of(CombatantManager, lambda one: ("encounter", one.encounter_id) if one.encounter_id else None)
