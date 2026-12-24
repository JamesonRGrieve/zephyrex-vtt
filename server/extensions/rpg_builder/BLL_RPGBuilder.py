# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_builder: character creation by the rules as written, under the campaign's system pack.

Ability scores first (the pack's ``ability_methods``; the 5e SRD: standard array, point buy, or 4d6
keep the highest three, six times). The server rolls, keeps the roll, and checks the scores applied
against the chosen method, then writes them as the character's ability values. The campaign's GM, or
the character's own player (rpg_dice's access rule). A player sets a character's scores once and
uses one roll per character; the GM may roll again or redo them.
"""

from __future__ import annotations

from typing import Any, ClassVar, Literal, Optional, Type

from fastapi import HTTPException
from pydantic import BaseModel as PlainModel
from pydantic import Field
from zephyrex.extensions.genealogy.BLL_Genealogy import PersonModel
from zephyrex.extensions.rpg_builder.Abilities import AbilityError, check_scores
from zephyrex.extensions.rpg_builder.Kits import (
    BUY_KIND, DONE, KIT_KINDS, KitError, coins_text, from_cp, has_gold, kit_of, option_named, option_text, options_of, shop, to_cp,
)
from zephyrex.extensions.rpg_builder.Kits import buy as buy_with
from zephyrex.extensions.rpg_builder.Npcs import pick
from zephyrex.extensions.rpg_builder.Pregen import EDITIONS, Document, Gap, PregenLine, name_key, parse_line, plan
from zephyrex.extensions.rpg_dice.BLL_RPGDice import CampaignManager, DiceManager, stat_name  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.D20 import proficiency_bonus  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.Items import item_named  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_modules.BLL_RPGModules import ModuleRecordManager  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_systems.BLL_RPGSystems import GameSystemManager  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_systems.Packs import load_pack  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager  # type: ignore[import-not-found]
from zephyrex.lib.CustomRoute import ExposeIn, custom_route
from zephyrex.lib.Environment import env
from zephyrex.logic.AbstractLogicManager import AbstractBLLManager, ApplicationModel, ModelMeta, UpdateMixinModel
from zephyrex.pydantic2.fastapi import RouterMixin
from zephyrex.pydantic2.fastapi.types import RouteType
from zephyrex.pydantic2.registry import BaseModel  # type: ignore[attr-defined]


def _awaited(answer: Any) -> Any:
    """An ability's answer, awaited when a backend-routed ability hands back a coroutine."""
    if hasattr(answer, "__await__"):
        from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run

        return _cache_sync_run(answer)
    return answer

Method = Literal["standard_array", "point_buy", "roll"]


class AbilityRollModel(ApplicationModel.Optional, UpdateMixinModel.Optional, PersonModel.Reference.Optional, metaclass=ModelMeta):
    Manager: ClassVar[Type["AbilityRollManager"]] = None
    scores: Optional[list[int]] = Field(None, description="The six totals rolled, in order")
    dice: Optional[list[list[int]]] = Field(None, description="Every die of each roll, kept and dropped")
    is_used: Optional[bool] = Field(False, description="Applied to the character's scores")
    table_comment: ClassVar[str] = "Ability scores the server rolled for a character (character creation)"

    class Create(BaseModel, PersonModel.Reference.ID.Optional):
        scores: Optional[list[int]] = None
        dice: Optional[list[list[int]]] = None

    class Update(BaseModel):
        pass

    class Search(ApplicationModel.Search, PersonModel.Reference.ID.Search):
        pass


class AbilityRollManager(AbstractBLLManager, RouterMixin):
    """Server-written only: no client routes."""

    _model = AbilityRollModel
    routes_to_register: ClassVar[list[RouteType] | None] = []


AbilityRollModel.Manager = AbilityRollManager


class PersonEnvelopeRequest(PlainModel):
    person_id: str


class OptionsEnvelope(PlainModel):
    options: PersonEnvelopeRequest


class RollRequest(PlainModel):
    person_id: str
    again: bool = Field(False, description="Roll a new set (the GM only)")


class RollEnvelope(PlainModel):
    roll: RollRequest


class ApplyRequest(PlainModel):
    person_id: str
    method: Method
    scores: dict[str, int] = Field(description="A score per ability slug")


class ApplyEnvelope(PlainModel):
    abilities: ApplyRequest


class AbilityOut(PlainModel):
    slug: str
    name: str
    short: Optional[str] = None
    score: Optional[float] = None


class RolledOut(PlainModel):
    scores: list[int]
    dice: list[list[int]]
    used: bool


class BuilderOptionsOut(PlainModel):
    person_id: str
    system: str
    gm: bool
    abilities: list[AbilityOut]
    methods: dict[str, Any]
    rolled: Optional[RolledOut]
    can_set: bool = Field(description="Whether the requester may set the scores now")


class BuilderOptionsEnvelope(PlainModel):
    builder: BuilderOptionsOut


class ChoicesEnvelope(PlainModel):
    choices: PersonEnvelopeRequest


class ChooseRequest(PlainModel):
    person_id: str
    kind: str = Field(description="A choice the pack's creation steps name (the 5e SRD: class, background, species)")
    trait_id: str


class ChooseEnvelope(PlainModel):
    choose: ChooseRequest


class ChoiceOptionOut(PlainModel):
    trait_id: Optional[str] = Field(None, description="The trait chosen (class, background, species); none for a kit or a purchase")
    key: Optional[str] = Field(None, description="A kit option's label (A, B…) or what to buy (an item's name, or 'done')")
    name: str
    description: Optional[str] = None


class ChoiceOut(PlainModel):
    kind: str
    chosen: Optional[ChoiceOptionOut]
    options: list[ChoiceOptionOut]
    note: Optional[str] = Field(None, description="The buy step's gold left")


class StepOut(PlainModel):
    step: int
    name: str
    choices: list[ChoiceOut] = Field(default_factory=list)


class ChoicesOut(PlainModel):
    person_id: str
    system: str
    gm: bool
    steps: list[StepOut]


class ChoicesResultEnvelope(PlainModel):
    builder: ChoicesOut


class NpcSheetRequest(PlainModel):
    person_id: str
    role: str = Field(description="What the NPC is in the story: barkeeper, guard, cult leader…")
    hint: str = Field("", description="A line about them, to help choose (\"a gruff tavern keeper\")")
    campaign_id: Optional[str] = Field(None, description="Checked against the person's campaign when given")
    replace: bool = Field(False, description="Overwrite a sheet the NPC already has")
    option_id: Optional[str] = Field(
        None, description="The block to build from: an npc_sheet_options id, or a block's name (\"Animated Armor\"); none picks the closest by role"
    )


class NpcSheetEnvelope(PlainModel):
    npc: NpcSheetRequest


class NpcOptionsRequest(PlainModel):
    campaign_id: str


class NpcOptionsEnvelope(PlainModel):
    npc_options: NpcOptionsRequest


class NpcOptionOut(PlainModel):
    """One thing the campaign's pack can build an NPC from: a stat block (srd-5e) for now."""

    id: str
    name: str
    level_or_cr: Optional[float] = Field(None, description="Its challenge rating (a stat block) or level (a class build)")
    class_name: Optional[str] = Field(None, serialization_alias="class", description="A class build's class; none for a stat block")
    subclass: Optional[str] = None
    summary: str = Field(description="What it is, for a model choosing among options: its numbers and what it's good at")


class NpcOptionsOut(PlainModel):
    system: Optional[str] = Field(None, description="The campaign's game system; none when it has no rules pack")
    options: list[NpcOptionOut] = Field(default_factory=list, description="Empty when the pack has nothing to build NPCs from")


class NpcOptionsResultEnvelope(PlainModel):
    npc_options: NpcOptionsOut


class NpcSheetOut(PlainModel):
    person_id: str
    system: str
    source: Literal["compendium", "template"]
    entry_name: str
    entry_uuid: Optional[str] = None
    has_sheet: bool
    hp: Optional[int] = Field(None, description="The block's hit points (the pack has no resource traits yet)")
    ac: Optional[int] = None
    cr: Optional[float] = None


class NpcSheetResultEnvelope(PlainModel):
    sheet: NpcSheetOut
    sheet_id: str = Field(description="The person whose sheet it is")
    source_name: str


class PregenRequest(PlainModel):
    person_id: str
    level: Optional[int] = Field(None, ge=1, description="The level to build to; none is its campaign's starting level, else 1")
    replace: bool = Field(False, description="Overwrite a sheet the pregen already has")
    fill: bool = Field(
        False,
        description="Keep a sheet the pregen already has (its authored scores, hit points, skills) and add only the resources it "
        "lacks (Level, so its Hit Point Dice) and the starting kit; replace wins over it",
    )
    dry_run: bool = Field(False, description="Report what would be built and what stays open; write nothing")


class PregenEnvelope(PlainModel):
    pregen: PregenRequest


class FinishRequest(PlainModel):
    person_id: str
    dry_run: bool = Field(False, description="Report what would be added and what stays open; write nothing")
    kits: dict[str, str] = Field(
        default_factory=dict, description="Starting-equipment options chosen by kind (class, background): {'class': 'B'}; the rest option A"
    )
    buy: list[str] = Field(default_factory=list, description="What a gold option's coins buy, in turn (builder_choices' buy step)")


class FinishEnvelope(PlainModel):
    finish: FinishRequest


class LevelsRequest(PlainModel):
    campaign_id: str


class LevelsEnvelope(PlainModel):
    levels: LevelsRequest


class LevelsOut(PlainModel):
    campaign_id: str
    system: Optional[str] = Field(None, description="The campaign's game system; none when it has no rules pack")
    max_level: int = Field(description="The highest level its characters can be built to (the pack's; 1 without one)")
    starting_level_max: int = Field(description="The highest level it offers to start at: its own cap within the pack's, else max_level")
    starting_level: int = Field(description="The level its characters start at (the campaign's, else 1), within the cap")


class LevelsResultEnvelope(PlainModel):
    levels: LevelsOut


class PregensRequest(PlainModel):
    campaign_id: str
    level: Optional[int] = Field(None, ge=1, description="Set the campaign's starting level first; none builds to the one it has")
    fill: bool = Field(False, description="Keep each sheet and add only what it lacks (Level, the kit), as build_pregen's fill")
    dry_run: bool = Field(False, description="Report what each build would write and give; write nothing")


class PregensEnvelope(PlainModel):
    pregens: PregensRequest


class PregenGapOut(PlainModel):
    what: str = Field(description="What is open: line, edition, level, class, background, species, abilities, equipment")
    detail: str


class PregenOut(PlainModel):
    person_id: str
    name: Optional[str] = None
    system: Optional[str] = None
    level: Optional[int] = None
    class_name: Optional[str] = None
    background: Optional[str] = None
    species: Optional[str] = None
    edition: Optional[str] = None
    has_sheet: bool = Field(description="Whether the pregen had sheet rows before this call")
    built: bool = Field(description="Whether a sheet was (or, in a dry run, would be) written")
    written: int = 0
    system_level: bool = Field(False, description="Whether the pregen is the instance's (open content: its scenario or itself written by SYSTEM), so its sheet is too")
    adopted: int = Field(0, description="Sheet rows an account had written on a system-level pregen, taken over by SYSTEM in place")
    abilities: dict[str, int] = Field(default_factory=dict, description="The standard array as the SRD places it for the class")
    saves: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list, description="Skills granted outright (proficient)")
    tools: list[str] = Field(default_factory=list, description="Tools granted outright (proficient), by the pack's tool slugs")
    features: list[str] = Field(default_factory=list, description="The granted features and spells, by name")
    hp: Optional[int] = Field(None, description="Level-1 hit points from these scores (before any open ability increase)")
    gaps: list[PregenGapOut] = Field(default_factory=list, description="Choices the rules leave open that the pregen's data doesn't settle")
    granted: list[str] = Field(
        default_factory=list,
        description="The starting equipment given to carry (the wiki's give_item), e.g. 'Javelin ×8', or in a dry run what would be; what they already carried isn't given again",
    )
    coins: dict[str, int] = Field(default_factory=dict, description="The starting kit's coins by currency (gp…): the sheet's, not items")


class PregenResultEnvelope(PlainModel):
    pregen: PregenOut


class PregensOut(PlainModel):
    campaign_id: str
    starting_level: int
    results: list[PregenOut] = Field(default_factory=list, description="Each player character with a builder line, built or re-levelled")
    skipped: list[dict[str, Any]] = Field(default_factory=list, description="Those that couldn't be built, with why")


class PregensResultEnvelope(PlainModel):
    pregens: PregensOut


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message})


def _reown(rows: Any, row_ids: list[str], owner_id: str) -> None:
    """Sheet rows taken over by another writer in place (their ids kept): a system-level pregen's
    sheet an account wrote before the ruling becomes SYSTEM's."""
    session = rows.db
    try:
        Row = rows.DB
        session.query(Row).filter(Row.id.in_(row_ids)).update({"created_by_user_id": owner_id}, synchronize_session=False)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


class BuilderManager(AbstractBLLManager[Any], RouterMixin):
    """Character creation's steps; no table of its own."""

    prefix: ClassVar[str | None] = "/v1/builder"
    tags: ClassVar[list[str] | None] = ["Builder"]
    routes_to_register: ClassVar[list[RouteType] | None] = []

    def _trusted(self, manager: type[Any]) -> Any:
        return manager.trusted(self.model_registry)

    def _dice(self) -> DiceManager:
        return DiceManager(requester_id=str(self.requester.id), model_registry=self.model_registry)

    def _context(self, person_id: str) -> tuple[Any, Any, bool, dict[str, Any], dict[str, Any]]:
        """The character, campaign, GM flag, pack and its ability methods; a 422 when the pack has none."""
        dice = self._dice()
        person, campaign, gm = dice._character(person_id)
        pack = dice._pack_for(campaign)
        methods = pack.get("ability_methods")
        if methods is None:
            raise _refuse(f"{pack['system']}'s pack has no ability score methods yet")
        return person, campaign, gm, pack, methods

    def _abilities(self, person_id: str, campaign: Any, gm: bool, pack: dict[str, Any]) -> list[tuple[dict[str, Any], Any, Optional[float]]]:
        dice = self._dice()
        found = []
        for one in pack["characteristics"]:
            trait = dice._trait_for(stat_name(one["name"]), campaign, gm)
            values = dice._person_values(person_id, trait.id)
            found.append((one, trait, max(values) if values else None))
        return found

    def _roll_of(self, person_id: str) -> Any | None:
        rolls = self._trusted(AbilityRollManager)
        rows = list(rolls.list(person_id=person_id))
        rows.sort(key=lambda row: row.created_at.timestamp() if row.created_at else 0)
        return rows[-1] if rows else None

    def options_for(self, person_id: str) -> BuilderOptionsOut:
        person, campaign, gm, pack, methods = self._context(person_id)
        abilities = self._abilities(person.id, campaign, gm, pack)
        rolled = self._roll_of(person.id)
        return BuilderOptionsOut(
            person_id=person.id,
            system=pack["system"],
            gm=gm,
            abilities=[AbilityOut(slug=one["slug"], name=one["name"], short=one.get("short"), score=score) for one, _, score in abilities],
            methods=methods,
            rolled=None if rolled is None else RolledOut(scores=rolled.scores or [], dice=rolled.dice or [], used=bool(rolled.is_used)),
            can_set=gm or all(score is None for _, _, score in abilities),
        )

    def roll_for(self, body: RollRequest) -> RolledOut:
        """Roll the pack's random generation (the 5e SRD: 4d6 keep the highest three, six times) and keep
        it. A player gets one roll per character; the GM may roll again."""
        person, _, gm, _, methods = self._context(body.person_id)
        existing = self._roll_of(person.id)
        if existing is not None and not (gm and body.again):
            return RolledOut(scores=existing.scores or [], dice=existing.dice or [], used=bool(existing.is_used))
        spec = methods["roll"]
        dice = self._dice()
        scores, every = [], []
        for _ in range(int(spec["count"])):
            rolled = dice.roll_formula(spec["formula"])
            scores.append(int(rolled.total))
            every.append([int(die.value) for term in rolled.terms for die in (term.dice or [])])
        self._trusted(AbilityRollManager).create(person_id=person.id, scores=scores, dice=every)
        return RolledOut(scores=scores, dice=every, used=False)

    def apply_for(self, body: ApplyRequest) -> BuilderOptionsOut:
        """Set the character's ability scores by a method, checked against it, and write them."""
        person, campaign, gm, pack, methods = self._context(body.person_id)
        abilities = self._abilities(person.id, campaign, gm, pack)
        if not gm and any(score is not None for _, _, score in abilities):
            raise _refuse("These scores are already set; the GM can redo them")
        rolled = self._roll_of(person.id) if body.method == "roll" else None
        if rolled is not None and rolled.is_used and not gm:
            raise _refuse("That roll has been used; the GM can roll again")
        try:
            check_scores(methods, [one["slug"] for one, _, _ in abilities], body.method, body.scores, (rolled.scores or []) if rolled else [])
        except AbilityError as error:
            raise _refuse(str(error)) from error
        # Server-written once the rules and the access rule have passed: the scores are the method's.
        rows = self._trusted(PersonTraitManager)
        for one, trait, _ in abilities:
            value = float(body.scores[one["slug"]])
            live = list(rows.list(person_id=person.id, trait_id=trait.id))
            if live:
                rows.update_trusted(id=live[0].id, value=value)
            else:
                rows.create(person_id=person.id, trait_id=trait.id, value=value)
        if rolled is not None:
            self._trusted(AbilityRollManager).update_trusted(id=rolled.id, is_used=True)
        return self.options_for(person.id)


    def _trait_records(self, column: str, values: list[Any]) -> list[Any]:
        """The module records of traits whose ``column`` (entity_id, source_id) is one of ``values``, in one read."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        if not values:
            return []
        records = self._trusted(ModuleRecordManager)
        return list(records.list(filters=[FieldComparison(records.Model, column, "in", values)], entity_type="trait") or [])

    def _feature_traits(self, result: Any) -> list[tuple[str, str]]:
        """The (id, name) of the trait each of a plan's features became, in the plan's order; one the
        module has no trait for is added to the plan's gaps."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        became: dict[str, str] = {}
        for record in self._trait_records("source_id", sorted(set(result.features))):
            if record.entity_id:
                became.setdefault(str(record.source_id), str(record.entity_id))
        traits = self._trusted(TraitManager)
        ids = sorted(set(became.values()))
        by_id = {str(one.id): one for one in traits.list(filters=[FieldComparison(traits.Model, "id", "in", ids)]) or []} if ids else {}
        found: list[tuple[str, str]] = []
        for source_id in result.features:
            trait = by_id.get(became.get(str(source_id), ""))
            if trait is None:
                result.gaps.append(Gap("feature", f"{source_id} isn't a trait in the module"))
                continue
            found.append((trait.id, trait.name or ""))
        return found

    def _available(self, campaign: Any, kind: str) -> list[Any]:
        """The traits of a kind a character in this campaign may choose: the campaign's own, then the
        system's (a content module's only while that module is enabled on the campaign: an
        instance-wide one always, a private line's once its GM enables it; dice's enabled_modules)."""
        traits = self._trusted(TraitManager)
        own = traits.list(campaign_id=campaign.id, kind=kind)
        dice = self._dice()
        enabled = dice.enabled_module_ids(campaign)
        shared = [trait for trait in traits.list(game_system_id=dice.system_id_of(campaign), kind=kind) if trait.campaign_id is None]
        # One read for them all: a read per trait is a pass over every module's records each.
        installed: dict[str, set[str]] = {}
        for row in self._trait_records("entity_id", [trait.id for trait in shared]):
            installed.setdefault(str(row.entity_id), set()).add(str(row.content_module_id))
        system = []
        for trait in shared:
            modules = installed.get(str(trait.id), set())
            if not modules or modules & enabled:
                system.append(trait)
        return sorted(own + system, key=lambda one: (one.name or "").casefold())

    def _chosen(self, person_id: str, kind: str) -> list[tuple[Any, Any]]:
        """The character's live rows of a kind, each with its trait."""
        found = []
        for row in self._trusted(PersonTraitManager).list(person_id=person_id):
            trait = self._trusted(TraitManager).get(id=row.trait_id) if row.trait_id else None
            if trait is not None and trait.kind == kind:
                found.append((row, trait))
        return found

    def _steps(self, pack: dict[str, Any]) -> list[dict[str, Any]]:
        creation = pack.get("creation")
        if creation is None:
            raise _refuse(f"{pack['system']}'s pack has no creation steps yet")
        return list(creation["steps"])

    def choices_for(
        self, person_id: str, equipment: bool = False, kits: Optional[dict[str, str]] = None, buy: Optional[list[str]] = None
    ) -> ChoicesOut:
        """The pack's creation steps with each choice's options and what the character has chosen.
        ``equipment`` adds the starting-equipment choices (_equipment_choices) after the picks
        ``kits`` and ``buy`` so far."""
        dice = self._dice()
        person, campaign, gm = dice._character(person_id)
        pack = dice._pack_for(campaign)

        def option(trait: Any) -> ChoiceOptionOut:
            return ChoiceOptionOut(trait_id=trait.id, name=trait.name or "Unnamed", description=getattr(trait, "description", None))

        steps = []
        for step in self._steps(pack):
            choices = []
            for kind in step.get("choices", []):
                chosen = self._chosen(person.id, kind)
                choices.append(
                    ChoiceOut(
                        kind=kind,
                        chosen=option(chosen[0][1]) if chosen else None,
                        options=[option(trait) for trait in self._available(campaign, kind)],
                    )
                )
            steps.append(StepOut(step=int(step["step"]), name=step["name"], choices=choices))
        if equipment:
            try:
                self._equipment_choices(person.id, pack, steps, dict(kits or {}), list(buy or []))
            except KitError as error:
                raise _refuse(str(error)) from error
        return ChoicesOut(person_id=person.id, system=pack["system"], gm=gm, steps=steps)

    def _equipment_choices(self, person_id: str, pack: dict[str, Any], steps: list[StepOut], kits: dict[str, str], buy: list[str]) -> None:
        """The starting equipment as choices (Kits.py; Zephyrex RPG, 2026-12-09): beside the chosen class
        and background, its kit ("kit:class", "kit:background": option A, B… or the gold instead), and
        when a gold option is chosen a "buy" step: the weapons and armor the class is proficient with
        that the gold left after ``buy`` affords, cheapest first, and "done". Nothing is stored: the
        picks are passed back here to narrow the list, and to finish_build to give them."""
        unknown = set(kits) - set(KIT_KINDS)
        if unknown:
            raise KitError(f"No starting-equipment choice for {', '.join(sorted(unknown))}: only class and background")
        names = {kind: str(found[0][1].name or "") for kind in KIT_KINDS for found in [self._chosen(person_id, kind)] if found}
        where = {choice.kind: step for step in steps for choice in step.choices}
        coins: dict[str, int] = {}
        for kind, name in names.items():
            kit = kit_of(pack, kind, name)
            if not options_of(kit):
                continue
            picked = option_named(kit, kits[kind], name) if kind in kits else None
            for currency, count in ((picked or options_of(kit)[0]).get("coins") or {}).items():
                coins[currency] = coins.get(currency, 0) + int(count)
            (where.get(kind) or steps[-1]).choices.append(
                ChoiceOut(
                    kind=KIT_KINDS[kind],
                    chosen=None if picked is None else ChoiceOptionOut(key=str(picked["label"]), name=option_text(picked)),
                    options=[ChoiceOptionOut(key=str(one["label"]), name=option_text(one)) for one in options_of(kit)],
                )
            )
        if "class" not in names or not has_gold(pack, kits, names):
            if buy:
                raise KitError("Nothing to buy with: no starting-equipment option chosen is gold")
            return
        _, left = buy_with(pack, names["class"], coins, buy)
        affordable = [(name, cost) for name, cost in shop(pack, names["class"]) if cost <= to_cp(left)]
        (where.get("class") or steps[-1]).choices.append(
            ChoiceOut(
                kind=BUY_KIND,
                chosen=None,
                options=[ChoiceOptionOut(key=name, name=f"{name} ({coins_text(from_cp(cost))})") for name, cost in affordable]
                + [ChoiceOptionOut(key=DONE, name="Done buying")],
                note=f"{coins_text(left)} left",
            )
        )

    def choose_for(self, body: ChooseRequest) -> ChoicesOut:
        """Record a creation choice (a class, background or species): one per kind; a player chooses
        once, the GM may change it."""
        dice = self._dice()
        person, campaign, gm = dice._character(body.person_id)
        pack = dice._pack_for(campaign)
        kinds = {kind for step in self._steps(pack) for kind in step.get("choices", [])}
        if body.kind not in kinds:
            raise _refuse(f"{pack['system']}'s creation has no {body.kind!r} choice")
        if body.trait_id not in {trait.id for trait in self._available(campaign, body.kind)}:
            raise _refuse(f"That isn't a {body.kind} this campaign offers")
        chosen = self._chosen(person.id, body.kind)
        if chosen and not gm:
            raise _refuse(f"The {body.kind} is already chosen; the GM can change it")
        rows = self._trusted(PersonTraitManager)
        for row, _ in chosen:
            rows.delete(id=row.id)
        rows.create(person_id=person.id, trait_id=body.trait_id)
        return self.choices_for(person.id)

    def npc_options_for(self, body: NpcOptionsRequest) -> NpcOptionsOut:
        """What the campaign's pack can build an NPC from (srd-5e: the SRD's creature stat blocks, every type), for
        a caller to choose among and pass to npc_sheet as option_id. Empty when the pack has none, or
        the campaign's system has no pack. The campaign's GM only."""
        dice = self._dice()
        campaign = dice._get(CampaignManager, "CampaignModel", body.campaign_id)
        requester = str(self.requester.id)
        if requester not in {str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner}:
            raise HTTPException(status_code=404, detail={"message": "Request searched CampaignModel and could not find the required record."})
        try:
            pack = dice._pack_for(campaign)
        except HTTPException:
            return NpcOptionsOut()
        names = {skill["slug"]: skill["name"] for skill in pack.get("skills", [])}
        options = []
        for block in (pack.get("npcs") or {}).get("blocks") or []:
            skilled = ", ".join(names.get(slug, slug) for slug in block.get("skills") or {})
            parts = [block.get("type"), f"CR {block['cr']:g}" if block.get("cr") is not None else None, f"{block['hp']} HP" if block.get("hp") else None,
                     f"AC {block['ac']}" if block.get("ac") else None, f"skilled in {skilled}" if skilled else None]
            options.append(NpcOptionOut(
                id=block["slug"], name=block["name"], level_or_cr=block.get("cr"), summary="; ".join(one for one in parts if one),
            ))
        return NpcOptionsOut(system=pack["system"], options=options)

    def npc_sheet_for(self, body: NpcSheetRequest) -> NpcSheetResultEnvelope:
        """An NPC's sheet from the closest compendium stat block of the campaign's pack (srd-5e: the
        SRD's creatures, every type) by role and hint, or the pack's generic block: its ability scores and skill
        proficiencies written as the NPC's, nothing invented. The campaign's GM only."""
        dice = self._dice()
        person, campaign, gm = dice._character(body.person_id)
        if not gm:
            raise HTTPException(status_code=404, detail={"message": "Request searched PersonModel and could not find the required record."})
        if body.campaign_id is not None and body.campaign_id != str(campaign.id):
            raise _refuse("That character isn't in this campaign")
        pack = dice._pack_for(campaign)
        npcs = pack.get("npcs")
        if not npcs:
            raise _refuse(f"{pack['system']}'s pack has no NPC stat blocks yet")
        abilities = self._abilities(person.id, campaign, gm, pack)
        if any(score is not None for _, _, score in abilities) and not body.replace:
            raise _refuse(f"{person.name or 'This character'} already has a sheet; pass replace to overwrite it")
        if body.option_id is not None:
            # By its id, or by the block's name as a note states it ("Stat block: SRD Animated Armor").
            def plain(name: str) -> str:  # a curly apostrophe as the PDF prints it matches the straight one
                return name.strip().replace("\u2019", "'").casefold()

            named = [one for one in npcs["blocks"] if one["slug"] == body.option_id or plain(one["name"]) == plain(body.option_id)]
            if not named:
                raise _refuse(f"{pack['system']} has no NPC option {body.option_id!r}; npc_sheet_options lists them")
            block, source = named[0], "compendium"
        else:
            block, source = pick(npcs["blocks"], npcs["generic"], body.role, body.hint)
        rows = self._trusted(PersonTraitManager)
        # The rows are made as the requester (the campaign's GM, checked above), so the GM's own list
        # and edits see the sheet; one the system made earlier is replaced, not updated in place.
        mine = PersonTraitManager(requester_id=str(self.requester.id), model_registry=self.model_registry)

        def write(trait_id: str, **values: Any) -> None:
            for row in rows.list(person_id=person.id, trait_id=trait_id):
                rows.delete(id=row.id)
            mine.create(person_id=person.id, trait_id=trait_id, **values)

        for one, trait, _ in abilities:
            write(trait.id, value=float(block["abilities"][one["slug"]]))
        names = {skill["slug"]: skill["name"] for skill in pack["skills"]}
        for slug, rank in (block.get("skills") or {}).items():
            if slug in names:
                write(dice._trait_for(stat_name(names[slug]), campaign, gm).id, rank=int(rank))
        # What combat reads (rpg_combat): the block's weapons, its hit points and AC, and its
        # Proficiency Bonus by its CR. A system without those templates (no 006 seed) skips them.
        templates = {
            (trait.kind, trait.slug): trait.id
            for trait in self._trusted(TraitManager).list(game_system_id=dice.system_id_of(campaign))
            if trait.campaign_id is None and trait.slug and trait.kind in ("weapon", "resource")
        }
        weapons = {one["name"].casefold(): one["slug"] for one in pack.get("weapons") or []}
        for attack in block.get("attacks") or []:
            slug = weapons.get(attack["name"].casefold())
            if slug and ("weapon", slug) in templates:
                write(templates[("weapon", slug)])
        held = {"hit-points": block.get("hp"), "armor-class": block.get("ac")}
        if block.get("cr") is not None:
            held["proficiency-bonus"] = proficiency_bonus(pack, max(1, int(block["cr"])))
        for slug, value in held.items():
            if value is not None and ("resource", slug) in templates:
                write(templates[("resource", slug)], value=float(value))
        # Which block it was, so combat attacks with the block's own natural weapons (a Slam, a Bite).
        dice._write_state(person.id, stat_block=block["slug"])
        sheet = NpcSheetOut(
            person_id=person.id,
            system=pack["system"],
            source=source,
            entry_name=block["name"],
            entry_uuid=block.get("uuid"),
            has_sheet=True,
            hp=block.get("hp"),
            ac=block.get("ac"),
            cr=block.get("cr"),
        )
        return NpcSheetResultEnvelope(sheet=sheet, sheet_id=person.id, source_name=block["name"])

    def _catalog(self, system_id: str) -> dict[str, dict[str, Document]]:
        """The system's class, background and species traits that came from a module, each with its
        record's source data (Foundry's system), by name_key."""
        traits = self._trusted(TraitManager)
        catalog: dict[str, dict[str, Document]] = {}
        # And the spells, which a caster's note names (one records read per kind: the SRD has hundreds).
        for kind in ("class", "background", "species", "spell"):
            found: dict[str, Document] = {}
            own = [trait for trait in traits.list(game_system_id=system_id, kind=kind) if trait.campaign_id is None]
            first: dict[str, Any] = {}
            for record in self._trait_records("entity_id", [trait.id for trait in own]):
                first.setdefault(str(record.entity_id), record)
            for trait in own:
                record = first.get(str(trait.id))
                if record is not None:
                    found[name_key(trait.name or "")] = Document(trait.id, record.source_id, trait.name or "", record.data or {})
            catalog[kind] = found
        return catalog

    def levels_for(self, body: LevelsRequest) -> LevelsOut:
        """The levels a campaign's characters can start at, for a starting-level slider: the pack's
        highest and the campaign's own. The campaign's GM, or anyone for a shared (TEMPLATE's or
        SYSTEM's) scenario, whose start screen every player opens before it's theirs (Zephyrex RPG,
        2026-11-26: the picker got a 404 on all seven adopted scenarios). Set it through the
        campaign's ``starting_level`` (PUT /v1/campaign/{id})."""
        dice = self._dice()
        campaign = dice._get(CampaignManager, "CampaignModel", body.campaign_id)
        if not self._gm_of(campaign) and not self._shared(campaign):
            raise HTTPException(status_code=404, detail={"message": "Request searched CampaignModel and could not find the required record."})
        try:
            pack = dice._pack_for(campaign)
        except HTTPException:
            pack = None
        top = int(((pack or {}).get("leveling") or {}).get("max_level") or 1)
        # A campaign's own cap (a one-shot's 1 to 4: the operator, 2026-11-25), never past the pack's.
        cap = min(top, int(getattr(campaign, "starting_level_max", None) or top))
        return LevelsOut(
            campaign_id=campaign.id,
            system=None if pack is None else pack["system"],
            max_level=top,
            starting_level_max=cap,
            starting_level=min(cap, int(getattr(campaign, "starting_level", None) or 1)),
        )

    def _gm_of(self, campaign: Any) -> bool:
        """Whether the requester is this campaign's GM (its user, or who made it)."""
        owners = {str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner}
        return str(self.requester.id) in owners

    @staticmethod
    def _shared(campaign: Any) -> bool:
        """Whether a campaign is the instance's shared copy (TEMPLATE's, or SYSTEM's before adoption)."""
        return str(getattr(campaign, "created_by_user_id", None) or "") in {str(env("TEMPLATE_ID")), str(env("SYSTEM_ID"))}

    def campaign_pregens_for(self, body: PregensRequest) -> PregensOut:
        """A campaign's (a scenario's) pregens built to its starting level, as the slider moves it:
        ``level`` sets the starting level first (within the pack's), then every player character with
        a builder line is built or rebuilt to it (build_pregen with replace). A character with no
        line (one a player built step by step) is left as it is. The campaign's GM only."""
        from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager

        levels = self.levels_for(LevelsRequest(campaign_id=body.campaign_id))
        # Reading a shared scenario's levels is anyone's; rebuilding its pregens stays its GM's.
        if not self._gm_of(self._dice()._get(CampaignManager, "CampaignModel", body.campaign_id)):
            raise HTTPException(status_code=404, detail={"message": "Request searched CampaignModel and could not find the required record."})
        if body.level is not None:
            if body.level > levels.starting_level_max:
                raise _refuse(f"This campaign's characters start at level {levels.starting_level_max} at most")
            if not body.dry_run:
                self._trusted(CampaignManager).update_trusted(id=body.campaign_id, starting_level=body.level)
        level = body.level if body.level is not None else levels.starting_level
        results: list[PregenOut] = []
        skipped: list[dict[str, Any]] = []
        people = self._trusted(PersonManager).list(campaign_id=body.campaign_id)
        for person in sorted((one for one in people if getattr(one, "kind", None) == "pc"), key=lambda one: one.name or ""):
            try:
                built = self.build_pregen_for(
                    PregenRequest(person_id=person.id, replace=not body.fill, fill=body.fill, level=level, dry_run=body.dry_run)
                )
            except HTTPException as error:
                detail = error.detail.get("message") if isinstance(error.detail, dict) else str(error.detail)
                skipped.append({"person_id": person.id, "name": person.name, "reason": detail})
                continue
            if built.class_name is None and not built.built:
                skipped.append({"person_id": person.id, "name": person.name, "reason": "No builder line in its description"})
                continue
            results.append(built)
        return PregensOut(campaign_id=body.campaign_id, starting_level=level, results=results, skipped=skipped)

    def build_pregen_for(self, body: PregenRequest) -> PregenOut:
        """A pregen's starting sheet by the SRD's creation rules (rpg_builder.Pregen): what its own
        line and the rules settle is written, every open choice is reported, nothing is guessed. A
        setting's pregen (no campaign) for its owner, under its setting's system; a campaign's
        character (a scenario's pregen) for the campaign's GM, under the campaign's system. Refused
        when it has a sheet, unless replace.

        A system-level pregen (operator, 2026-11-25: "The out of the box scenarios, pregens,
        everything with the SRD should also be system level down to campaigns which are user
        level"): its scenario, or the pregen itself, is SYSTEM's. Its sheet is built by the server
        (requester SYSTEM, tools/pregen-backfill --system) and written as SYSTEM, so every account
        reads it; a sheet an account wrote on it earlier is taken over in place (adopted, same row
        ids) rather than refused. A playthrough copies it at start as the player's own."""
        from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager

        persons = self._trusted(PersonManager)
        person = next(iter(persons.list(id=body.person_id)), None)
        requester = str(self.requester.id)
        campaign = None
        if person is not None and getattr(person, "campaign_id", None) is not None:
            campaign = next(iter(self._trusted(CampaignManager).list(id=person.campaign_id)), None)
            allowed = set() if campaign is None else {
                str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner
            }
        else:
            allowed = set() if person is None else {
                str(owner) for owner in (getattr(person, "user_id", None), getattr(person, "created_by_user_id", None)) if owner
            }
        system_id_user = str(env("SYSTEM_ID"))
        # The shared copy's owner (the operator, 2026-11-25): TEMPLATE, SYSTEM writing and rebuilding.
        template = str(env("TEMPLATE_ID"))
        owner_of = campaign if campaign is not None else person
        system_level = owner_of is not None and str(getattr(owner_of, "created_by_user_id", None) or "") in {system_id_user, template}
        if system_level:
            allowed.add(system_id_user)
        if person is None or requester not in allowed:
            raise HTTPException(status_code=404, detail={"message": "Request searched PersonModel and could not find the required record."})
        system_id = self._dice().system_id_of(campaign if campaign is not None else person)
        system = None if system_id is None else self._trusted(GameSystemManager).get(id=system_id)
        pack = None if system is None or not system.slug else load_pack(system.slug)
        if pack is None:
            raise _refuse("This pregen's campaign or setting has no game system with a rules pack")
        catalog = self._catalog(str(system.id))
        # Its line is in its description (genealogy's), or its entry (the wiki's Plate value, as JSON text).
        text = " ".join(str(getattr(person, name, None) or "") for name in ("description", "summary", "entry"))
        line = parse_line(text, [document.name for document in catalog["class"].values()])
        # The level to build to: the caller's, else the campaign's starting level (a scenario's), else 1.
        target = body.level if body.level is not None else (getattr(campaign, "starting_level", None) if campaign is not None else None)
        result = plan(line, catalog, pack, level=target, text=text)

        traits = self._trusted(TraitManager)
        feature_ids = self._feature_traits(result)
        by_slug = {
            (trait.kind, trait.slug): trait.id
            for trait in traits.list(game_system_id=system.id)
            if trait.campaign_id is None and trait.kind in ("characteristic", "skill", "resource", "save", "tool") and trait.slug
        }
        rows = self._trusted(PersonTraitManager)
        existing = rows.list(person_id=person.id)
        adopted = 0
        if existing and body.fill and not body.replace:
            return self._fill(person, campaign, pack, line, result, feature_ids, existing, by_slug, system_level, body.dry_run)
        if system_level and existing and not body.replace:
            theirs = [row.id for row in existing if str(getattr(row, "created_by_user_id", None) or "") != template]
            if theirs and not body.dry_run:
                _reown(rows, theirs, template)
            adopted = len(theirs)
            granted = self._grant_kit(person, campaign, result, system_id_user, dry_run=body.dry_run) if result.buildable else []
            return self._pregen_out(person, pack, line, result, feature_ids, existing, False, 0, system_level, adopted, granted)
        if existing and not body.replace and not body.dry_run:
            raise _refuse(f"{person.name or 'This pregen'} already has a sheet; pass replace to overwrite it")

        wanted: list[dict[str, Any]] = [{"trait_id": trait_id} for trait_id in result.origins.values()]
        wanted += [{"trait_id": trait_id} for trait_id, _ in feature_ids]
        for slug, score in result.abilities.items():
            if ("characteristic", slug) in by_slug:
                wanted.append({"trait_id": by_slug[("characteristic", slug)], "value": float(score)})
        for slug in result.skills:
            if ("skill", slug) in by_slug:
                wanted.append({"trait_id": by_slug[("skill", slug)], "rank": 1})
        # The class's saving throw proficiencies (rpg_traits 008: one "save" template per ability).
        for slug in result.saves:
            if ("save", f"{slug}-save") in by_slug:
                wanted.append({"trait_id": by_slug[("save", f"{slug}-save")], "rank": 1})
        # The class's and background's tool proficiencies (rpg_traits 009: one "tool" template per tool).
        wanted += [{"trait_id": by_slug[("tool", slug)], "rank": 1} for slug in result.tools if ("tool", slug) in by_slug]
        # Combat and rest read these (rpg_combat): the hit points, the Proficiency Bonus and the level built to.
        resources = {
            "hit-points": result.hp,
            "proficiency-bonus": proficiency_bonus(pack, result.level) if pack.get("proficiency") else None,
            # The level built to: rest's Hit Point Dice are one per level (Zephyrex RPG, 2026-11-28).
            "level": result.level,
        }
        for slug, value in resources.items():
            if value is not None and ("resource", slug) in by_slug:
                wanted.append({"trait_id": by_slug[("resource", slug)], "value": float(value)})
        wanted = list({row["trait_id"]: row for row in wanted}.values())

        written = 0
        granted: list[str] = []
        if result.buildable and not body.dry_run:
            for row in existing:
                rows.delete(id=row.id)
            # Made as the requester (the pregen's owner, checked above), so their own list sees the
            # sheet; a system-level pregen's as SYSTEM, which every account reads.
            writer = system_id_user if system_level else str(self.requester.id)
            mine = PersonTraitManager(requester_id=writer, model_registry=self.model_registry)
            made = [mine.create(person_id=person.id, **row).id for row in wanted]
            if system_level and made:
                _reown(rows, [str(one) for one in made], template)
            written = len(wanted)
            granted = self._grant_kit(person, campaign, result, writer)
        elif result.buildable:
            granted = self._grant_kit(person, campaign, result, str(self.requester.id), dry_run=True)
        return self._pregen_out(person, pack, line, result, feature_ids, existing, result.buildable, written, system_level, adopted, granted)

    def finish_build_for(self, body: FinishRequest) -> PregenOut:
        """A character made step by step (builder_choices, choose) finished by the SRD's creation
        rules, as build_pregen finishes a pregen from its line (Zephyrex RPG, 2026-12-08: Garrow Venn
        had a class, background and species and nothing else, so he fought at no hit points with no
        weapon): its chosen class, background and species are its line, at its campaign's starting
        level. The standard array as the SRD places it for the class, unless it has scores of its own
        (rolled or bought: those are kept, and its hit points follow them); the skills and features
        granted outright; Hit Points, Proficiency Bonus and Level; and the starting kit through the
        wiki's give_item. Only what it doesn't hold is added, so a second call adds nothing; every
        choice the rules leave open is a gap. The campaign's GM or the character's player."""
        dice = self._dice()
        person, campaign, _ = dice._character(body.person_id)
        system_id = dice.system_id_of(campaign)
        system = None if system_id is None else self._trusted(GameSystemManager).get(id=system_id)
        pack = None if system is None or not system.slug else load_pack(system.slug)
        if pack is None:
            raise _refuse("This character's campaign has no game system with a rules pack")
        catalog = self._catalog(str(system.id))
        named = {kind: (found[0][1].name or "") if found else "" for kind in ("class", "background", "species") for found in [self._chosen(person.id, kind)]}
        line = PregenLine(1, named["species"], named["class"], named["background"], EDITIONS[-1])
        by_slug = {
            (trait.kind, trait.slug): trait.id
            for trait in self._trusted(TraitManager).list(game_system_id=system.id)
            if trait.campaign_id is None and trait.kind in ("characteristic", "skill", "resource", "save", "tool") and trait.slug
        }
        rows = self._trusted(PersonTraitManager)
        existing = list(rows.list(filters=[rows.DB.deleted_at.is_(None)], person_id=person.id))
        held = {str(row.trait_id): row for row in existing}
        slugs = {str(trait_id): slug for (kind, slug), trait_id in by_slug.items() if kind == "characteristic"}
        own = {slugs[trait_id]: int(row.value) for trait_id, row in held.items() if trait_id in slugs and row.value is not None}
        text = " ".join(str(getattr(person, name, None) or "") for name in ("description", "summary", "entry"))
        unknown = set(body.kits) - set(KIT_KINDS)
        if unknown:
            raise _refuse(f"No starting-equipment choice for {', '.join(sorted(unknown))}: only class and background")
        try:
            result = plan(
                line, catalog, pack, level=getattr(campaign, "starting_level", None), text=text, scores=own or None,
                kits=body.kits, buy=body.buy,
            )
        except KitError as error:
            raise _refuse(str(error)) from error

        traits = self._trusted(TraitManager)
        feature_ids = self._feature_traits(result)

        wanted: list[dict[str, Any]] = [{"trait_id": trait_id} for trait_id in result.origins.values()]
        wanted += [{"trait_id": trait_id} for trait_id, _ in feature_ids]
        if not own:
            wanted += [
                {"trait_id": by_slug[("characteristic", slug)], "value": float(score)}
                for slug, score in result.abilities.items()
                if ("characteristic", slug) in by_slug
            ]
        wanted += [{"trait_id": by_slug[("skill", slug)], "rank": 1} for slug in result.skills if ("skill", slug) in by_slug]
        wanted += [{"trait_id": by_slug[("save", f"{slug}-save")], "rank": 1} for slug in result.saves if ("save", f"{slug}-save") in by_slug]
        wanted += [{"trait_id": by_slug[("tool", slug)], "rank": 1} for slug in result.tools if ("tool", slug) in by_slug]
        resources = {
            "hit-points": result.hp,
            "proficiency-bonus": proficiency_bonus(pack, result.level) if pack.get("proficiency") else None,
            "level": result.level,
        }
        wanted += [
            {"trait_id": by_slug[("resource", slug)], "value": float(value)}
            for slug, value in resources.items()
            if value is not None and ("resource", slug) in by_slug
        ]
        missing = [row for row in {str(row["trait_id"]): row for row in wanted}.values() if str(row["trait_id"]) not in held]
        writer = str(self.requester.id)
        if result.buildable and missing and not body.dry_run:
            mine = PersonTraitManager(requester_id=writer, model_registry=self.model_registry)
            for row in missing:
                mine.create(person_id=person.id, **row)
        # The kit is the campaign's items, which its GM reads and a player may not: given as the GM.
        gm_id = str(getattr(campaign, "user_id", None) or getattr(campaign, "created_by_user_id", None) or writer)
        granted = self._grant_kit(person, campaign, result, gm_id, dry_run=body.dry_run) if result.buildable else []
        return self._pregen_out(
            person, pack, line, result, feature_ids, existing, result.buildable, len(missing) if result.buildable else 0, False, 0, granted
        )

    def _fill(
        self, person: Any, campaign: Any, pack: dict[str, Any], line: Any, result: Any, feature_ids: list[tuple[str, str]],
        existing: list[Any], by_slug: dict[tuple[str, str], str], system_level: bool, dry_run: bool,
    ) -> PregenOut:
        """An authored sheet kept as it is (Zephyrex RPG, 2026-11-28: the vault's pregens have their own
        scores and hit points, which a rebuild would overwrite): only the resources it holds no value
        for are added (Level, at the level built to, so a rest has its Hit Point Dice), with the
        spells its note names that it lacks (2026-12-04: a wizard's note naming his cantrips gave a
        filled sheet none), and the starting kit is given (nothing already carried twice)."""
        held = {str(row.trait_id) for row in existing}
        values = {"level": result.level, "hit-points": result.hp}
        if pack.get("proficiency"):
            values["proficiency-bonus"] = proficiency_bonus(pack, result.level)
        missing = [
            {"trait_id": by_slug[("resource", slug)], "value": float(value)}
            for slug, value in values.items()
            if value is not None and ("resource", slug) in by_slug and str(by_slug[("resource", slug)]) not in held
        ]
        # The class's saving throw proficiencies: the rules fix them, so an authored sheet lacking them gets them.
        missing += [
            {"trait_id": by_slug[("save", f"{slug}-save")], "rank": 1}
            for slug in result.saves
            if ("save", f"{slug}-save") in by_slug and str(by_slug[("save", f"{slug}-save")]) not in held
        ]
        # And its tool proficiencies, likewise fixed by its class and background (Zephyrex RPG scen203:
        # a rogue's lock-pick had no Proficiency Bonus).
        missing += [
            {"trait_id": by_slug[("tool", slug)], "rank": 1}
            for slug in result.tools
            if ("tool", slug) in by_slug and str(by_slug[("tool", slug)]) not in held
        ]
        # Only the spells: an authored sheet's features may be its own records under their own names,
        # and the module's copies beside them would be doubles. Its note's spells it has none of.
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        granted = [str(one) for one, _ in feature_ids]
        traits = self._trusted(TraitManager)
        spells = {str(trait.id) for trait in traits.list(filters=[FieldComparison(traits.Model, "id", "in", granted)], kind="spell")} if granted else set()
        missing += [{"trait_id": trait_id} for trait_id, _ in feature_ids if str(trait_id) in spells and str(trait_id) not in held]
        template = str(env("TEMPLATE_ID"))
        writer = str(env("SYSTEM_ID")) if system_level else str(self.requester.id)
        if result.buildable and missing and not dry_run:
            rows = PersonTraitManager(requester_id=writer, model_registry=self.model_registry)
            made = [rows.create(person_id=person.id, **row).id for row in missing]
            if system_level:
                _reown(self._trusted(PersonTraitManager), [str(one) for one in made], template)
        granted = self._grant_kit(person, campaign, result, writer, dry_run=dry_run) if result.buildable else []
        return self._pregen_out(
            person, pack, line, result, feature_ids, existing, result.buildable, len(missing) if result.buildable else 0, system_level, 0, granted
        )

    def _grant_kit(self, person: Any, campaign: Any, result: Any, writer: str, dry_run: bool = False) -> list[str]:
        """The starting equipment the plan gives (option A) put in the character's hands through the
        wiki's give_item, as ``writer``: each item matched by name (the packs' own names, as the
        wiki's compendium_import keeps them) among the campaign's own items, then its setting's,
        then its game system's; one they already carry isn't given again, so a rebuild never
        doubles it. An item the wiki has no Item for is reported as a gap. A dry run matches and
        reports without giving. The kit's coins aren't items (the packs have none): they are
        reported as ``coins``."""
        from zephyrex.extensions.AbstractExtensionProvider import loaded_ability

        give = loaded_ability(self.model_registry, "rpg_core", "give_item")
        carried_by = loaded_ability(self.model_registry, "rpg_core", "items_carried")
        wanted = list(result.equipment)
        if not wanted:
            return []
        if give is None or carried_by is None:
            result.gaps.append(Gap("equipment", "The wiki offers no give_item: the starting equipment isn't given"))
            return []
        carried = _awaited(carried_by(self.model_registry, str(env("SYSTEM_ID")), person_ids=[str(person.id)]))
        have = {str(one.get("item_id")) for one in ((carried or {}).get("items") or {}).get(str(person.id), [])}
        granted: list[str] = []
        for name, count in wanted:
            item = item_named(self.model_registry, campaign, (name,), result.line.edition if result.line else None)
            if item is None:
                result.gaps.append(Gap("equipment", f"No item called {name!r} in the wiki: not given"))
                continue
            if str(item.id) in have:
                continue
            if not dry_run:
                _awaited(give(self.model_registry, writer, person_id=str(person.id), item_id=str(item.id), quantity=int(count)))
            have.add(str(item.id))
            granted.append(f"{item.name} ×{count}" if count > 1 else str(item.name))
        return granted

    @staticmethod
    def _pregen_out(
        person: Any, pack: dict[str, Any], line: Any, result: Any, feature_ids: list[tuple[str, str]],
        existing: list[Any], built: bool, written: int, system_level: bool, adopted: int, granted: Optional[list[str]] = None,
    ) -> PregenOut:
        return PregenOut(
            person_id=person.id,
            name=person.name,
            system=pack["system"],
            level=result.level if line else None,
            class_name=line.klass if line else None,
            background=line.background if line else None,
            species=line.species if line else None,
            edition=line.edition if line else None,
            has_sheet=bool(existing),
            built=built,
            written=written,
            system_level=system_level,
            adopted=adopted,
            abilities=result.abilities,
            saves=result.saves,
            skills=result.skills,
            tools=result.tools,
            features=[name for _, name in feature_ids],
            hp=result.hp,
            gaps=[PregenGapOut(what=gap.what, detail=gap.detail) for gap in result.gaps],
            granted=list(granted or []),
            coins=dict(getattr(result, "coins", {}) or {}),
        )

    @custom_route(
        method="POST",
        path="/levels",
        input_model=LevelsEnvelope,
        output_model=LevelsResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="The levels a campaign's characters can start at: the pack's highest and the campaign's own (its GM)",
    )
    def levels_route(self, body: LevelsEnvelope) -> LevelsResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return LevelsResultEnvelope(levels=builder.levels_for(body.levels))

    @custom_route(
        method="POST",
        path="/pregens",
        input_model=PregensEnvelope,
        output_model=PregensResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="A campaign's pregens built or re-levelled to its starting level, set first if given (its GM)",
    )
    def pregens_route(self, body: PregensEnvelope) -> PregensResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return PregensResultEnvelope(pregens=builder.campaign_pregens_for(body.pregens))

    @custom_route(
        method="POST",
        path="/pregen",
        input_model=PregenEnvelope,
        output_model=PregenResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="A setting pregen's starting sheet by the SRD's creation rules; open choices reported (its owner)",
    )
    def pregen_route(self, body: PregenEnvelope) -> PregenResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return PregenResultEnvelope(pregen=builder.build_pregen_for(body.pregen))

    @custom_route(
        method="POST",
        path="/finish",
        input_model=FinishEnvelope,
        output_model=PregenResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="A character made step by step finished from its chosen class, background and species by the SRD's rules (its GM or player)",
    )
    def finish_route(self, body: FinishEnvelope) -> PregenResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return PregenResultEnvelope(pregen=builder.finish_build_for(body.finish))

    @custom_route(
        method="POST",
        path="/npc-sheet",
        input_model=NpcSheetEnvelope,
        output_model=NpcSheetResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="An NPC's sheet from the closest compendium stat block by role (the campaign's GM)",
    )
    def npc_sheet_route(self, body: NpcSheetEnvelope) -> NpcSheetResultEnvelope:
        return self.npc_sheet_for(body.npc)

    @custom_route(
        method="POST",
        path="/npc-options",
        input_model=NpcOptionsEnvelope,
        output_model=NpcOptionsResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="What the campaign's pack can build an NPC from, to choose among for npc-sheet (the campaign's GM)",
    )
    def npc_options_route(self, body: NpcOptionsEnvelope) -> NpcOptionsResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return NpcOptionsResultEnvelope(npc_options=builder.npc_options_for(body.npc_options))

    @custom_route(
        method="POST",
        path="/choices",
        input_model=ChoicesEnvelope,
        output_model=ChoicesResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="A character's creation steps under the pack, each choice's options and what's chosen",
    )
    def choices_route(self, body: ChoicesEnvelope) -> ChoicesResultEnvelope:
        return ChoicesResultEnvelope(builder=self.choices_for(body.choices.person_id))

    @custom_route(
        method="POST",
        path="/choose",
        input_model=ChooseEnvelope,
        output_model=ChoicesResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="Record a creation choice (the 5e SRD: a class, background or species)",
    )
    def choose_route(self, body: ChooseEnvelope) -> ChoicesResultEnvelope:
        return ChoicesResultEnvelope(builder=self.choose_for(body.choose))

    @custom_route(
        method="POST",
        path="/options",
        input_model=OptionsEnvelope,
        output_model=BuilderOptionsEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="A character's ability score methods under the pack, their scores and any kept roll",
    )
    def options_route(self, body: OptionsEnvelope) -> BuilderOptionsEnvelope:
        return BuilderOptionsEnvelope(builder=self.options_for(body.options.person_id))

    @custom_route(
        method="POST",
        path="/ability-roll",
        input_model=RollEnvelope,
        output_model=RolledOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="Roll a character's ability scores by the pack's random generation, kept on the server",
    )
    def roll_route(self, body: RollEnvelope) -> RolledOut:
        return self.roll_for(body.roll)

    @custom_route(
        method="POST",
        path="/abilities",
        input_model=ApplyEnvelope,
        output_model=BuilderOptionsEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="Set a character's ability scores by a method (standard array, point buy, or their roll)",
    )
    def abilities_route(self, body: ApplyEnvelope) -> BuilderOptionsEnvelope:
        return BuilderOptionsEnvelope(builder=self.apply_for(body.abilities))


class NpcSheetManager(AbstractBLLManager[Any], RouterMixin):
    """POST /v1/sheet/npc: the same as /v1/builder/npc-sheet, at the path rpg-ai's lite edition calls."""

    prefix: ClassVar[str | None] = "/v1/sheet"
    tags: ClassVar[list[str] | None] = ["Builder"]
    routes_to_register: ClassVar[list[RouteType] | None] = []

    @custom_route(
        method="POST",
        path="/npc",
        input_model=NpcSheetEnvelope,
        output_model=NpcSheetResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Builder",),
        summary="An NPC's sheet from the closest compendium stat block by role (the campaign's GM)",
    )
    def npc_route(self, body: NpcSheetEnvelope) -> NpcSheetResultEnvelope:
        builder = BuilderManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return builder.npc_sheet_for(body.npc)
