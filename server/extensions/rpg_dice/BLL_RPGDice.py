# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_dice: saved formulas and roll tables (OBJECT_PLAN §4), and the referee's rolls and checks.

``POST /v1/dice/roll`` rolls a formula; ``POST /v1/dice/check`` rolls one for a character, with
``@stat`` references resolved from their traits (Check.py). Both roll on the server with
``secrets.SystemRandom``, so neither a player nor a model can choose a result (docs/DESIGN.md,
Principle 2). Results are returned, not stored: writing them to the wiki's ``rpg_log`` is its own
item (docs/DESIGN.md, Progress).

Who may check is decided once: the campaign's GM, or the character's own player; anyone else gets
the same 404 as a character that doesn't exist. Past that, the stats are read as the system (a
trusted read), so a GM's hidden traits still count in a player's own check. What comes back is what
the requester may see. A player may name the system's stat templates and the campaign traits they can
read; any other name is ``unknown_stat``, the same as one that doesn't exist. Contributions from
records they can't read are folded into one ``hidden`` step with only their net effect, so a check
never reveals a hidden value. Per-record hiding waits for acl_rbac (docs/DESIGN.md, Progress).
"""

from __future__ import annotations

import json
import re
import secrets
import uuid
from datetime import datetime, timezone
from typing import Any, ClassVar, Literal, Optional, Type

from fastapi import HTTPException
from pydantic import BaseModel as PlainModel
from pydantic import Field
from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager, PersonModel
from zephyrex.extensions.rpg_dice.Check import Contribution, Step, check, resolve
from zephyrex.extensions.rpg_dice.Dice import MAX_FORMULA_LENGTH, DiceError, roll
from zephyrex.extensions.rpg_dice.Percentile import TestError
from zephyrex.extensions.rpg_dice.Percentile import test as percentile_test
from zephyrex.extensions.rpg_core.BLL_RPGCore import CampaignManager, CampaignModel  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_systems.BLL_RPGSystems import GameSystemManager, GameSystemModel  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_systems.Packs import load_pack  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.D20 import d20_test  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_modules.BLL_RPGModules import CampaignModuleManager, ContentModuleManager, ModuleRecordManager  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import (  # type: ignore[import-not-found]
    DerivativeTraitManager,
    PersonTraitManager,
    TraitManager,
)
from zephyrex.extensions.world_inventory.BLL_WorldInventory import (  # type: ignore[import-not-found]
    ItemInstanceManager,
    ItemManager,
)
from zephyrex.extensions.world_spatial.BLL_WorldSpatial import LocationManager  # type: ignore[import-not-found]
from zephyrex.lib.CustomRoute import ExposeIn, custom_route
from zephyrex.lib.Environment import env
from zephyrex.logic.AbstractLogicManager import (
    AbstractBLLManager,
    ApplicationModel,
    DescriptionMixinModel,
    ModelMeta,
    NameMixinModel,
    NumericalSearchModel,
    StringSearchModel,
    UpdateMixinModel,
)
from zephyrex.pydantic2.fastapi import RouterMixin
from zephyrex.pydantic2.fastapi.types import RouteType
from zephyrex.pydantic2.registry import BaseModel  # type: ignore[attr-defined]

_SYSTEM_RANDOM = secrets.SystemRandom()
_STAT_REFERENCE = re.compile(r"@([A-Za-z_][A-Za-z0-9_]*)")
_NOT_A_WORD = re.compile(r"[^a-z0-9]+")
MAX_QUALIFIERS = 20
# As many people as the wiki's items_carried answers for in one call.
MAX_PEOPLE_NOW = 100
# Where an item is worn or wielded: a location of these kinds bound to the character.
WORN_LOCATION_KINDS = frozenset({"equipment_slot", "body_part"})


def live_draw(sides: int) -> int:
    """A face from 1 to ``sides`` from the operating system's random source."""
    return _SYSTEM_RANDOM.randint(1, sides)


def stat_name(name: str) -> str:
    """How a trait is named in a formula: ``Sleight of Hand`` is ``@sleight_of_hand``."""
    return _NOT_A_WORD.sub("_", name.strip().lower()).strip("_")


# ---------------------------------------------------------------------------
# Saved formulas and roll tables (OBJECT_PLAN §4 rpg_dice)
# ---------------------------------------------------------------------------


class DiceFormulaModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    DescriptionMixinModel.Optional,
    GameSystemModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["DiceFormulaManager"]] = None
    formula: Optional[str] = Field(None, description="Dice notation (rpg_dice Dice.py)")
    table_comment: ClassVar[str] = "A saved formula, e.g. a system's attack roll; game_system_id NULL = any system"

    class Create(BaseModel, GameSystemModel.Reference.ID.Optional):
        name: str = Field(...)
        formula: str = Field(..., max_length=MAX_FORMULA_LENGTH)
        description: Optional[str] = None

    class Update(BaseModel):
        name: Optional[str] = None
        formula: Optional[str] = Field(None, max_length=MAX_FORMULA_LENGTH)
        description: Optional[str] = None

    class Search(ApplicationModel.Search, GameSystemModel.Reference.ID.Search):
        name: Optional[StringSearchModel] = None


class RollTableModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    DescriptionMixinModel.Optional,
    GameSystemModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["RollTableManager"]] = None
    formula: Optional[str] = Field(None, description="The roll that picks an entry")
    table_comment: ClassVar[str] = "A roll table (random encounters, loot); its entries cover the formula's range"

    class Create(BaseModel, GameSystemModel.Reference.ID.Optional):
        name: str = Field(...)
        formula: str = Field(..., max_length=MAX_FORMULA_LENGTH)
        description: Optional[str] = None

    class Update(BaseModel):
        name: Optional[str] = None
        formula: Optional[str] = Field(None, max_length=MAX_FORMULA_LENGTH)
        description: Optional[str] = None

    class Search(ApplicationModel.Search, GameSystemModel.Reference.ID.Search):
        name: Optional[StringSearchModel] = None


class RollTableEntryModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    RollTableModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["RollTableEntryManager"]] = None
    range_low: Optional[int] = Field(None, description="The lowest roll that picks this entry")
    range_high: Optional[int] = Field(None, description="The highest roll that picks this entry")
    result_text: Optional[str] = Field(None)
    result_entity_type: Optional[str] = Field(None, description="What the entry names, if a record")
    result_entity_id: Optional[str] = Field(None)
    weight: Optional[int] = Field(None, description="Draw weight, for tables rolled by weight")
    table_comment: ClassVar[str] = "One row of a roll table: a range of results and what it gives"

    class Create(BaseModel, RollTableModel.Reference.ID.Optional):
        range_low: int = Field(...)
        range_high: int = Field(...)
        result_text: Optional[str] = None
        result_entity_type: Optional[str] = None
        result_entity_id: Optional[str] = None
        weight: Optional[int] = None

    class Update(BaseModel):
        range_low: Optional[int] = None
        range_high: Optional[int] = None
        result_text: Optional[str] = None
        result_entity_type: Optional[str] = None
        result_entity_id: Optional[str] = None
        weight: Optional[int] = None

    class Search(ApplicationModel.Search, RollTableModel.Reference.ID.Search):
        range_low: Optional[NumericalSearchModel] = None
        range_high: Optional[NumericalSearchModel] = None


class LocationLootModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    CampaignModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """That a campaign's location has had its generated loot (roll_location_loot, Loot.py), and what
    it was: rolled once a playthrough, never again."""

    Manager: ClassVar[Type["LocationLootManager"]] = None
    location_id: Optional[str] = Field(None, description="The wiki location rolled for")
    result: Optional[str] = Field(None, description="What was rolled and placed, as JSON text")
    table_comment: ClassVar[str] = "A location's generated loot, rolled once a playthrough (homebrew table over the SRD's)"

    class Create(BaseModel, CampaignModel.Reference.ID):
        location_id: str = Field(..., max_length=64)
        result: Optional[str] = None

    class Update(BaseModel):
        result: Optional[str] = None

    class Search(ApplicationModel.Search, CampaignModel.Reference.ID.Search):
        location_id: Optional[StringSearchModel] = None


class LocationLootManager(AbstractBLLManager, RouterMixin):
    """Written by the server alone (roll_location_loot, after its GM check); anyone else is refused."""

    _model = LocationLootModel

    def _server_only(self) -> None:
        if str(self.requester.id) not in {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}:
            raise HTTPException(status_code=403, detail={"message": "Generated loot is recorded by roll_location_loot"})

    def create(self, **kwargs: Any) -> Any:
        self._server_only()
        return super().create(**kwargs)

    def update(self, id: str, **kwargs: Any) -> Any:
        self._server_only()
        return super().update(id=id, **kwargs)

    def delete(self, id: str) -> Any:
        self._server_only()
        return super().delete(id=id)


class DiceStateModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    PersonModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """A character's dice state (Inspiration.py): the inspiration they hold under their pack's rule
    (the SRD 5.2's Heroic Inspiration: one or none), why it was last given, and the test they last
    rolled, which a spent inspiration rerolls a die of."""

    Manager: ClassVar[Type["DiceStateManager"]] = None
    inspiration: Optional[int] = Field(0, description="Inspiration held (the SRD 5.2: at most 1)")
    inspiration_reason: Optional[str] = Field(None, description="Why it was last given")
    last_test: Optional[str] = Field(None, description="The test last rolled ({id, request, rolls}), as JSON text")
    stat_block: Optional[str] = Field(None, description="The pack's stat block the sheet was built from (npc_sheet), by slug")
    table_comment: ClassVar[str] = "A character's dice state: the inspiration held, and the test last rolled"

    class Create(BaseModel, PersonModel.Reference.ID):
        inspiration: int = 0
        inspiration_reason: Optional[str] = None
        last_test: Optional[str] = None
        stat_block: Optional[str] = None

    class Update(BaseModel):
        inspiration: Optional[int] = None
        inspiration_reason: Optional[str] = None
        last_test: Optional[str] = None
        stat_block: Optional[str] = None

    class Search(ApplicationModel.Search, PersonModel.Reference.ID.Search):
        pass


class DiceStateManager(AbstractBLLManager, RouterMixin):
    """Read and written by the server alone (Inspiration.py, after its GM or player check; the sheet
    and test_options show it): a REST caller is refused, so a test's dice aren't open to anyone."""

    _model = DiceStateModel

    def _server_only(self) -> None:
        if str(self.requester.id) not in {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}:
            raise HTTPException(status_code=403, detail={"message": "Dice state is kept by test, grant_inspiration and spend_inspiration"})

    def get(self, **kwargs: Any) -> Any:
        self._server_only()
        return super().get(**kwargs)

    def list(self, **kwargs: Any) -> Any:
        self._server_only()
        return super().list(**kwargs)

    def search(self, *args: Any, **kwargs: Any) -> Any:
        self._server_only()
        return super().search(*args, **kwargs)

    def count(self, **kwargs: Any) -> int:
        self._server_only()
        return super().count(**kwargs)

    def create(self, **kwargs: Any) -> Any:
        self._server_only()
        return super().create(**kwargs)

    def update(self, id: str, **kwargs: Any) -> Any:
        self._server_only()
        return super().update(id=id, **kwargs)

    def delete(self, id: str) -> Any:
        self._server_only()
        return super().delete(id=id)


class DiceFormulaManager(AbstractBLLManager, RouterMixin):
    _model = DiceFormulaModel


class RollTableManager(AbstractBLLManager, RouterMixin):
    _model = RollTableModel


class RollTableEntryManager(AbstractBLLManager, RouterMixin):
    _model = RollTableEntryModel


DiceFormulaModel.Manager = DiceFormulaManager
RollTableModel.Manager = RollTableManager
RollTableEntryModel.Manager = RollTableEntryManager
LocationLootModel.Manager = LocationLootManager
DiceStateModel.Manager = DiceStateManager

ALL_MODELS: list[type] = [DiceFormulaModel, RollTableModel, RollTableEntryModel]


# ---------------------------------------------------------------------------
# Rolls and checks
# ---------------------------------------------------------------------------


class RollRequest(PlainModel):
    formula: str = Field(..., max_length=MAX_FORMULA_LENGTH)


class RollEnvelope(PlainModel):
    roll: RollRequest


class DieOut(PlainModel):
    value: int
    kept: bool
    note: Optional[str] = None


class TermOut(PlainModel):
    notation: str
    dice: list[DieOut]
    value: int


class RollOut(PlainModel):
    formula: str
    total: int
    terms: list[TermOut]
    stats: dict[str, int]


class RollResultEnvelope(PlainModel):
    roll: RollOut


class CheckRequest(PlainModel):
    person_id: str
    formula: str = Field(..., max_length=MAX_FORMULA_LENGTH)
    target: Optional[float] = None
    compare: Literal[">=", "<="] = ">="
    qualifiers: list[str] = Field(default_factory=list, max_length=MAX_QUALIFIERS)


class CheckEnvelope(PlainModel):
    check: CheckRequest


class StepOut(PlainModel):
    id: str
    operation: str
    size: float
    result: float


class StatOut(PlainModel):
    """Why a stat is what it is (V21's breakdown): its base and each contribution in order."""

    name: str
    trait_id: str
    base: float
    value: float
    steps: list[StepOut]


class CheckOut(RollOut):
    person_id: str
    target: Optional[float]
    compare: str
    success: Optional[bool]
    margin: Optional[float]
    resolved: list[StatOut]


class CheckResultEnvelope(PlainModel):
    check: CheckOut


MAX_MODIFIERS = 20


class TestRequest(PlainModel):
    person_id: str
    # A characteristic or skill of the campaign's system pack, by slug (might, repair).
    name: str = Field(..., max_length=100)
    # A difficulty of the pack (a d100 pack: easy … very hard); none is the pack's default.
    difficulty: Optional[str] = Field(None, max_length=40)
    modifiers: list[int] = Field(default_factory=list, max_length=MAX_MODIFIERS)
    # Which specialisation of a specialist skill (Lore: "Stars"); required for those, refused
    # for the rest. Matched case-insensitively against the character's own.
    specialisation: Optional[str] = Field(None, max_length=100)
    # Advantage or Disadvantage, for a pack whose test has them (the 5e SRD: two d20s, the higher or
    # the lower kept); refused for a pack without.
    advantage: Optional[Literal["advantage", "disadvantage"]] = None


class TestEnvelope(PlainModel):
    test: TestRequest


class TestOut(PlainModel):
    person_id: str
    system: str
    name: str
    specialisation: Optional[str] = None
    kind: Literal["characteristic", "skill", "tool"]
    characteristic: StatOut
    skill_rank: Optional[int]
    trained: bool
    target: int
    roll: int
    success: bool
    degrees: Optional[int] = Field(
        None, description="Degrees of success or failure, for a system that has them (d100); none for a d20 test (5e has none)"
    )
    natural: Optional[Literal["success", "failure"]]
    steps: list[dict[str, Any]]
    mechanic: Literal["d100-degrees", "d20"] = Field(
        "d100-degrees", description="How the result reads: d100 roll-under with degrees, or a d20 against a DC (no degrees)"
    )
    natural_roll: Optional[int] = Field(
        None, description="A d20 test's natural 20 or 1 (the die as it fell); on a check the SRD gives it no automatic result"
    )
    total: Optional[int] = Field(None, description="A d20 test's roll plus its modifiers (none for d100 roll-under)")
    test_kind: str = Field("d100-under", description="The pack's test: d100-under (percentile) or d20-over (5e)")
    no_sheet: bool = Field(False, description="Rolled for a character with no value for it, as the pack's rules say")
    advantage: Optional[Literal["advantage", "disadvantage"]] = Field(None, description="Rolled with Advantage or Disadvantage")
    rolls: list[int] = Field(default_factory=list, description="Every die rolled for the test; ``roll`` is the one kept")
    test_id: Optional[str] = Field(
        None, description="This test, for spend_inspiration to reroll a die of (only the character's latest test; none where the pack has no inspiration)"
    )
    inspiration: Optional["InspirationOut"] = Field(None, description="The character's inspiration after this test; none where the pack has none")
    rerolled: Optional[dict[str, Any]] = Field(
        None, description="A spent inspiration's reroll: {die (index into rolls), was, now, rule}; the new roll stands"
    )


class InspirationOut(PlainModel):
    name: str = Field(..., description="The pack's name for it (the SRD 5.2: Heroic Inspiration)")
    held: int = Field(0, description="How many the character holds")
    max: int = Field(1, description="The most a character holds")
    reason: Optional[str] = Field(None, description="Why it was last given")
    can_spend: bool = Field(False, description="Held, and a test to reroll a die of is the character's latest")
    rule: str = Field("", description="What spending it does, in the pack's words")
    cite: Optional[str] = None


class GrantInspirationOut(PlainModel):
    person_id: str
    pack_has_it: bool
    granted: bool = Field(False, description="Given now")
    already: bool = Field(False, description="Already held; the SRD: it's lost unless given to a player character who lacks it")
    inspiration: Optional[InspirationOut] = None
    reason: Optional[str] = None


TestOut.model_rebuild()


class TestResultEnvelope(PlainModel):
    test: TestOut


class TestOptionsRequest(PlainModel):
    person_id: str


class TestOptionsEnvelope(PlainModel):
    options: TestOptionsRequest


class TestOptionOut(PlainModel):
    slug: str
    name: str
    short: Optional[str] = None
    characteristic: Optional[str] = None
    untrainable: bool = False
    # A specialist skill's specialisations this character holds (rank 1+), for a tray to offer.
    specialisations: list[str] = Field(default_factory=list)


class DifficultyOut(PlainModel):
    slug: str
    modifier: int
    dc: Optional[int] = None


class TestOptionsOut(PlainModel):
    person_id: str
    system: str
    characteristics: list[TestOptionOut]
    skills: list[TestOptionOut]
    tools: list[TestOptionOut] = Field(
        default_factory=list, description="The pack's tools a check can name (its slug, as test's name), each with its ability; none in a pack without tools"
    )
    difficulties: list[DifficultyOut]
    default_difficulty: str
    # Whether the character has a sheet under this pack (any of its characteristics set); without one
    # a tray offers formulas only.
    has_sheet: bool = True
    test_kind: str = Field("d100-under", description="The pack's test: d100-under (percentile) or d20-over (5e)")
    inspiration: Optional[InspirationOut] = Field(None, description="The character's inspiration under the pack's rule; none where it has none")


class TestOptionsResultEnvelope(PlainModel):
    options: TestOptionsOut


class SheetRequest(PlainModel):
    person_id: str


class SheetEnvelope(PlainModel):
    sheet: SheetRequest


class SheetEntry(PlainModel):
    trait_id: str
    slug: Optional[str]
    name: str
    kind: Optional[str]
    value: Optional[float] = None
    rank: Optional[int] = None
    specialisation: Optional[str] = None


class SheetItem(PlainModel):
    id: str
    item_id: Optional[str]
    name: Optional[str]
    quantity: int = 1


class SheetOut(PlainModel):
    person_id: str
    name: Optional[str]
    system: Optional[str]
    has_sheet: bool
    characteristics: list[SheetEntry]
    skills: list[SheetEntry]
    resources: list[SheetEntry]
    origins: list[SheetEntry]
    abilities: list[SheetEntry]
    gear: list[SheetItem]
    state: Optional[dict[str, Any]] = Field(
        None,
        description="What fights, rests and potions left (rpg_combat): hp and hp_max, hit_dice {die, total, spent, left}, "
        "exhaustion, conditions; none without rpg_combat",
    )
    inspiration: Optional[InspirationOut] = Field(None, description="The character's inspiration under the pack's rule; none where it has none")


class GearNow(PlainModel):
    name: Optional[str]
    quantity: int = 1


class PersonNowOut(PlainModel):
    """A character's present state in brief (people_now)."""

    hp: Optional[int] = Field(None, description="Hit points now; none without any on record")
    hp_max: Optional[int] = None
    conditions: list[str] = Field(default_factory=list)
    gear: list[GearNow] = Field(default_factory=list)


class SheetResultEnvelope(PlainModel):
    sheet: SheetOut


class InitiativeRequest(PlainModel):
    person_id: str


class InitiativeEnvelope(PlainModel):
    initiative: InitiativeRequest


class InitiativeOut(PlainModel):
    person_id: str
    system: str
    dice: str
    roll: int
    characteristic: str
    value: float
    bonus: int
    total: int


class InitiativeResultEnvelope(PlainModel):
    initiative: InitiativeOut


class ChanceOut(PlainModel):
    """A luck roll: a d100 at or under the chance the GM's decision gave (the operator, 2026-12-03:
    an item nobody modelled that might be there, e.g. coin left on a bar's table)."""

    roll: int = Field(..., description="The d100, 1 to 100")
    chance: int = Field(..., description="The chance in percent, 1 to 99")
    success: bool = Field(..., description="The roll was at or under the chance")
    text: str = Field(..., description="The roll as a line for the table")


def initiative_bonus(value: float, kind: str) -> int:
    """A characteristic's initiative bonus by the pack's rule: ``tens``, its tens digit (a percentile
    lines' characteristic bonus); ``modifier``, (value − 10) / 2 rounded down (d20 ability modifiers)."""
    if kind == "tens":
        return int(value) // 10
    if kind == "modifier":
        return (int(value) - 10) // 2
    raise ValueError(f"unknown initiative bonus {kind!r}")


# A sheet's sections by trait kind; any other kind is an ability (talents, traits, powers, feats…).
SHEET_CHARACTERISTICS = frozenset({"characteristic", "attribute"})
SHEET_ORIGINS = frozenset({"homeworld", "background", "role", "elite-advance", "divination", "origin", "class", "subclass", "species"})


def _refused(error: DiceError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"message": error.message, "code": "dice_formula", "errors": [{"type": error.code, "loc": ["formula"]}]},
    )


def _not_found(model: str) -> HTTPException:
    return HTTPException(
        status_code=404, detail={"message": f"Request searched {model} and could not find the required record."}
    )


def _now_like(moment: datetime) -> datetime:
    now = datetime.now(timezone.utc)
    return now if moment.tzinfo is not None else now.replace(tzinfo=None)


def _same(text: Optional[str]) -> str:
    """A specialisation as compared: trimmed and case-folded, "" for none."""
    return (text or "").strip().casefold()


def _live(row: Any) -> bool:
    """A trait value still in force: no expiry, or one still ahead."""
    expires = getattr(row, "expires_at", None)
    return expires is None or expires > _now_like(expires)


HIDDEN_STEP = "hidden"


def fold_hidden(base: float, steps: list[Step], visible: set[str]) -> list[StepOut]:
    """The steps a requester may see: each run of steps from records they can't read becomes one
    ``hidden`` step carrying only the net change, so no hidden value can be read back out."""
    shown: list[StepOut] = []
    before = base
    for step in steps:
        if step.id in visible:
            shown.append(StepOut(**step.as_dict()))
        elif shown and shown[-1].id == HIDDEN_STEP:
            shown[-1] = StepOut(
                id=HIDDEN_STEP, operation=HIDDEN_STEP, size=step.result - (before - shown[-1].size), result=step.result
            )
        else:
            shown.append(StepOut(id=HIDDEN_STEP, operation=HIDDEN_STEP, size=step.result - before, result=step.result))
        before = step.result
    return shown


class DiceManager(AbstractBLLManager[Any], RouterMixin):
    """The referee's rolls; no table of its own."""

    prefix: ClassVar[str | None] = "/v1/dice"
    tags: ClassVar[list[str] | None] = ["Dice"]
    routes_to_register: ClassVar[list[RouteType] | None] = []

    def _manager(self, manager: type[Any]) -> Any:
        """A manager as the requester sees records."""
        return manager(requester_id=str(self.requester.id), model_registry=self.model_registry)

    def _trusted(self, manager: type[Any]) -> Any:
        """A manager reading as the system, once the access rule has passed (as update_trusted)."""
        return manager.trusted(self.model_registry)

    def _readable(self, manager: type[Any], record_id: str) -> bool:
        """Whether the requester could read this record themselves."""
        try:
            self._manager(manager).get(id=record_id)
        except HTTPException:
            return False
        return True

    def roll_formula(self, formula: str) -> RollOut:
        try:
            return RollOut(**roll(formula, live_draw).as_dict())
        except DiceError as error:
            raise _refused(error) from error

    def _get(self, manager: type[Any], model: str, record_id: str) -> Any:
        try:
            return self._trusted(manager).get(id=record_id)
        except HTTPException as error:
            raise _not_found(model) from error

    def _person_rows(self, person_id: str, trait_id: Any) -> list[Any]:
        """The person's sheet rows of one trait. Their whole sheet is read once per call (a manager
        serves one call, and this one never writes sheet rows), then indexed by trait: a roll or a
        test used to list them once per trait and per derivative source (the operator's "Fix the
        trait table problem", 2026-12-14: dev's person_traits took 71K sequential scans)."""
        cache: dict[str, dict[str, list[Any]]] = self.__dict__.setdefault("_rows_by_person", {})
        if str(person_id) not in cache:
            by_trait: dict[str, list[Any]] = {}
            for row in self._trusted(PersonTraitManager).list(person_id=person_id) or []:
                if row.trait_id is not None:
                    by_trait.setdefault(str(row.trait_id), []).append(row)
            cache[str(person_id)] = by_trait
        return cache[str(person_id)].get(str(trait_id), [])

    def _person_values(self, person_id: str, trait_id: str) -> list[float]:
        return [float(row.value) for row in self._person_rows(person_id, trait_id) if row.value is not None and _live(row)]

    @staticmethod
    def _named(manager: Any, name: str, **scope: Any) -> list[Any]:
        """The traits (in ``scope``: a campaign's, a system's) ``@name`` can mean, read by name, never
        the scope's whole table: the name with its underscores as spaces, case aside ("Sleight of
        Hand"), else the slug with them as hyphens ("thieves-tools"), else, for a name neither spells
        (stat_name drops other characters too), the scope's whole list as before. The framework's
        ilike takes % and _ literally, so each read is an exact, case-blind match; the caller checks
        stat_name exactly."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        spaced = FieldComparison(manager.Model, "name", "ilike", name.replace("_", " "))
        found = list(manager.list(filters=[spaced], **scope) or [])
        if any(stat_name(trait.name or "") == name for trait in found):
            return found
        slugged = FieldComparison(manager.Model, "slug", "in", sorted({name.replace("_", "-"), name}))
        found = list(manager.list(filters=[slugged], **scope) or [])
        if any(stat_name(trait.name or "") == name for trait in found):
            return found
        return list(manager.list(**scope) or [])

    def _trait_for(self, name: str, campaign: Any, gm: bool) -> Any:
        """The trait ``@name`` means in this campaign: the campaign's own over its system's template.

        A system's templates (``campaign_id`` NULL: Dexterity, Strength, the stats the rules define)
        are public to every member of the campaign. A campaign's own traits are nameable by a player
        only if they can read them, so a GM's secret (a Curse not yet discovered) answers exactly as
        a name that doesn't exist. Per-record hiding of templates waits for acl_rbac.
        """
        # Once per name in a call (a roll's several @stats, a test's skill, ability and Level).
        memo: dict[tuple[str, str, bool], Any] = self.__dict__.setdefault("_trait_memo", {})
        key = (name, str(campaign.id), bool(gm))
        if key not in memo:
            traits = self._trusted(TraitManager)
            named = [
                trait
                for trait in self._named(traits, name, campaign_id=campaign.id)
                if stat_name(trait.name or "") == name and (gm or self._readable(TraitManager, trait.id))
            ]
            if not named and self.system_id_of(campaign) is not None:
                named = self._system_trait(name, campaign)
            memo[key] = named
        named = memo[key]
        if not named:
            raise _refused(DiceError("unknown_stat", f"There is no stat called @{name}"))
        if len(named) > 1:
            raise _refused(DiceError("ambiguous_stat", f"More than one trait is called @{name}"))
        return named[0]

    def _system_trait(self, name: str, campaign: Any) -> list[Any]:
        """The system-level traits (``campaign_id`` NULL) ``@name`` can mean in this campaign. A trait
        installed by a content module counts only when that module is enabled on the campaign
        (enabled_modules: an instance-wide one always, a private line's when its GM enabled it), and
        then it wins over the system's templates; another account's private module is never one of
        them, though a trusted read lists it."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        # By name in the query, never the system's whole table (about 4.7K rows each time).
        traits = self._trusted(TraitManager)
        candidates = [
            trait
            for trait in self._named(traits, name, game_system_id=self.system_id_of(campaign))
            if trait.campaign_id is None and stat_name(trait.name or "") == name
        ]
        if not candidates:
            return []
        enabled = self.enabled_module_ids(campaign)
        records = self._trusted(ModuleRecordManager)
        installed: dict[str, set[str]] = {}
        in_candidates = FieldComparison(records.Model, "entity_id", "in", [trait.id for trait in candidates])
        for row in records.list(filters=[in_candidates], entity_type="trait") or []:
            installed.setdefault(str(row.entity_id), set()).add(str(row.content_module_id))
        from_modules, templates = [], []
        for trait in candidates:
            modules = installed.get(str(trait.id), set())
            if not modules:
                templates.append(trait)
            elif modules & enabled:
                from_modules.append(trait)
        return from_modules or templates

    def _worn_items(self, person_id: str) -> set[str]:
        """The items the person wears or wields: instances placed in one of their equipment slots or
        body parts (a world_spatial location of that kind bound to them, OBJECT_PLAN §4). An item in
        a pack, or only carried, doesn't count."""
        slots = {
            location.id
            for location in self._trusted(LocationManager).list(associated_person_id=person_id)
            if location.kind in WORN_LOCATION_KINDS
        }
        if not slots:
            return set()
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        # Only the instances in those slots (it listed every item instance there is, then filtered).
        instances = self._trusted(ItemInstanceManager)
        found = instances.list(filters=[FieldComparison(instances.Model, "location_id", "in", sorted(slots))]) or []
        return {instance.item_id for instance in found if instance.location_id in slots}

    def _resolve(self, person_id: str, trait: Any, qualifiers: list[str], worn: set[str], gm: bool) -> StatOut:
        contributions = []
        visible: set[str] = set()
        for row in self._trusted(DerivativeTraitManager).list(target_trait_id=trait.id):
            if row.operation is None or row.value is None:
                continue
            if row.source_trait_id is not None:
                own = self._person_values(person_id, row.source_trait_id)
                source: Literal["trait", "item", "constant"] = "trait"
                source_value = sum(own) if own else None
            elif row.source_item_id is not None:
                source, source_value = "item", None
            else:
                source, source_value = "constant", None
            if gm or (
                self._readable(DerivativeTraitManager, row.id)
                and (row.source_trait_id is None or self._readable(TraitManager, row.source_trait_id))
            ):
                visible.add(row.id)
            contributions.append(
                Contribution(
                    id=row.id,
                    operation=row.operation,
                    value=float(row.value),
                    order_index=row.order_index or 0,
                    stacking_group=row.stacking_group,
                    qualifier=row.qualifier,
                    source=source,
                    source_value=source_value,
                    item_active=row.source_item_id in worn,
                )
            )
        resolved = resolve(self._person_values(person_id, trait.id), contributions, qualifiers)
        return StatOut(
            name=stat_name(trait.name or ""),
            trait_id=trait.id,
            base=resolved.base,
            value=resolved.value,
            steps=fold_hidden(resolved.base, list(resolved.steps), visible),
        )

    def _players_of(self, person: Any) -> set[str]:
        """Who plays a character: the person's own player (user_id), and whoever holds a seat for
        them at a table (rpg_table's controller_id: a playthrough's copied pregens are played
        through seats). rpg_table builds on rpg_dice, so it's read only when it's loaded."""
        found = {str(person.user_id)} if getattr(person, "user_id", None) else set()
        try:
            from zephyrex.extensions.rpg_table.BLL_RPGTable import TableSeatManager  # type: ignore[import-not-found]
        except ImportError:
            return found
        seats = self._trusted(TableSeatManager)
        for seat in seats.list(person_id=person.id):
            if getattr(seat, "controller_id", None):
                found.add(str(seat.controller_id))
        return found

    def _runs(self, campaign: Any) -> bool:
        """Whether the requester is the campaign's GM: its owner (user_id) or, for a campaign created
        without one (an import), its creator; or the server."""
        return str(self.requester.id) in {
            str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner
        } | {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}

    def _by_id(self, manager: type[Any], ids: Any) -> dict[str, Any]:
        """Records by id, read as the system in one list; one that isn't there is absent."""
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        wanted = sorted({str(one) for one in ids if one})
        if not wanted:
            return {}
        reader = self._trusted(manager)
        rows = reader.list(filters=[FieldComparison(reader.Model, "id", "in", wanted)]) or []
        return {str(row.id): row for row in rows if getattr(row, "deleted_at", None) is None}

    def _characters(self, person_ids: list[str]) -> list[tuple[Any, Any]]:
        """Those of ``person_ids`` that _character would answer, each with their campaign, under the
        same rule; the rest (another's, unknown, in no campaign) are left out. A few lists in all,
        however many people."""
        people = self._by_id(PersonManager, person_ids)
        campaigns = self._by_id(CampaignManager, (getattr(one, "campaign_id", None) for one in people.values()))
        runs = {campaign_id: self._runs(campaign) for campaign_id, campaign in campaigns.items()}
        requester = str(self.requester.id)
        placed = {key: one for key, one in people.items() if str(getattr(one, "campaign_id", None) or "") in campaigns}
        allowed = {key for key, one in placed.items() if runs[str(one.campaign_id)] or str(getattr(one, "user_id", None) or "") == requester}
        others = sorted(set(placed) - allowed)
        if others:
            try:
                from zephyrex.extensions.rpg_table.BLL_RPGTable import TableSeatManager  # type: ignore[import-not-found]
            except ImportError:
                pass  # no rpg_table: nobody plays through a seat
            else:
                from zephyrex.logic.AbstractLogicManager.models import FieldComparison

                seats = self._trusted(TableSeatManager)
                for seat in seats.list(filters=[FieldComparison(seats.Model, "person_id", "in", others)], controller_id=requester) or []:
                    allowed.add(str(seat.person_id))
        return [(one, campaigns[str(one.campaign_id)]) for key, one in placed.items() if key in allowed]

    def people_now(self, person_ids: list[str]) -> dict[str, PersonNowOut]:
        """Several characters' present state, by person id: hit points, conditions and gear, as each
        one's sheet_for has them. Read together, not a sheet each (Zephyrex RPG, 2026-12-22: 1.0 to
        2.9 s a story request on dev)."""
        wanted = sorted({str(one).strip() for one in person_ids if str(one).strip()})
        if len(wanted) > MAX_PEOPLE_NOW:
            raise HTTPException(status_code=422, detail={"message": f"At most {MAX_PEOPLE_NOW} people"})
        found = self._characters(wanted)
        if not found:
            return {}
        systems = {str(campaign.id): self.system_id_of(campaign) for campaign in {str(one.id): one for _, one in found}.values()}
        try:
            from zephyrex.extensions.rpg_combat.Recovery import hit_points_and_conditions  # type: ignore[import-not-found]
        except ImportError:
            states: dict[str, dict[str, Any]] = {}  # no rpg_combat: no lasting state to show
        else:
            states = hit_points_and_conditions(self.model_registry, {str(person.id): systems[str(campaign.id)] for person, campaign in found})
        gear = self._gear_of([str(person.id) for person, _ in found])
        return {
            str(person.id): PersonNowOut(
                **states.get(str(person.id), {}),
                gear=[GearNow(name=one.name, quantity=one.quantity) for one in gear.get(str(person.id), [])],
            )
            for person, _ in found
        }

    def _character(self, person_id: str) -> tuple[Any, Any, bool]:
        """The character, their campaign, and whether the requester is its GM. Only the campaign's
        GM and the character's player (their own, or their seat's) get past; anyone else gets the same answer as a
        character that isn't there, so nobody learns which ids exist."""
        person = self._get(PersonManager, "PersonModel", person_id)
        requester = str(self.requester.id)
        campaign_id = getattr(person, "campaign_id", None)
        campaign = None if campaign_id is None else self._get(CampaignManager, "CampaignModel", campaign_id)
        gm = campaign is not None and self._runs(campaign)
        if not gm and requester not in self._players_of(person):
            raise _not_found("PersonModel")
        if campaign is None:
            raise HTTPException(
                status_code=422,
                detail={"message": "This character isn't in a campaign, so they have no stats to check"},
            )
        return person, campaign, gm

    def check_for(self, body: CheckRequest) -> CheckOut:
        person, campaign, gm = self._character(body.person_id)
        worn = self._worn_items(person.id)
        names = list(dict.fromkeys(_STAT_REFERENCE.findall(body.formula)))
        traits = [self._trait_for(name, campaign, gm) for name in names]
        resolved = [self._resolve(person.id, trait, body.qualifiers, worn, gm) for trait in traits]
        try:
            checked = check(
                body.formula, live_draw, {stat.name: stat.value for stat in resolved}, body.target, body.compare
            )
        except DiceError as error:
            raise _refused(error) from error
        return CheckOut(**checked.as_dict(), person_id=person.id, resolved=resolved)

    def _skill_rows(self, person_id: str, skill: Any, campaign: Any, gm: bool) -> list[Any]:
        """The character's live, ranked rows of a skill (one per specialisation for specialist skills)."""
        try:
            trait = self._trait_for(stat_name(skill["name"]), campaign, gm)
        except HTTPException:
            return []
        return [row for row in self._person_rows(person_id, trait.id) if row.rank is not None and _live(row)]

    def _skill_rank(
        self, person_id: str, skill: Any, campaign: Any, gm: bool, specialisation: Optional[str] = None
    ) -> Optional[int]:
        """The rank (1–4) the character holds in a skill (of a specialist skill: in that
        specialisation), or None when they hold it untrained."""
        rows = self._skill_rows(person_id, skill, campaign, gm)
        if skill["specialist"]:
            wanted = _same(specialisation)
            rows = [row for row in rows if _same(getattr(row, "specialisation", None)) == wanted]
        ranks = [int(row.rank) for row in rows]
        return max(ranks) if ranks else None

    def system_id_of(self, campaign: Any) -> Optional[str]:
        """The campaign's game system: its own, else (a vault-imported scenario or its playthrough,
        made with a setting but no system) the one system of its setting that has a rules pack.
        None when neither says (no setting, or a setting whose systems have several packs or none)."""
        own = getattr(campaign, "game_system_id", None)
        if own is not None:
            return str(own)
        setting_id = getattr(campaign, "setting_id", None)
        if setting_id is None:
            return None
        systems = self._trusted(GameSystemManager).list(setting_id=setting_id)
        packed = [system for system in systems if system.slug and load_pack(system.slug) is not None]
        return str(packed[0].id) if len(packed) == 1 else None

    def enabled_modules(self, campaign: Any) -> list[Any]:
        """The content modules a campaign plays with: every instance-wide one of its game system
        (open content such as the SRD, TEMPLATE's or SYSTEM's: the operator, 2026-11-25, "The public
        domain stuff is instance wide", so no campaign has to switch it on, an imported scenario and
        its playthroughs included), then those its GM enabled (CampaignModule), a private line's."""
        modules = self._trusted(ContentModuleManager)
        system_id = self.system_id_of(campaign)
        shared = {str(env("TEMPLATE_ID")), str(env("SYSTEM_ID"))}
        found = (
            [
                module
                for module in modules.list(game_system_id=system_id)
                if str(getattr(module, "created_by_user_id", None) or "") in shared
            ]
            if system_id is not None
            else []
        )
        seen = {str(module.id) for module in found}
        for link in self._trusted(CampaignModuleManager).list(campaign_id=campaign.id):
            if str(link.content_module_id) in seen:
                continue
            try:
                found.append(modules.get(id=link.content_module_id))
            except HTTPException:
                continue
            seen.add(str(link.content_module_id))
        return found

    def enabled_module_ids(self, campaign: Any) -> set[str]:
        """The ids of the campaign's enabled_modules."""
        return {str(module.id) for module in self.enabled_modules(campaign)}

    def _module_pack(self, campaign: Any, system: Any) -> Optional[dict[str, Any]]:
        """A system with no committed pack (a private instance's lines) runs by the rules of a content
        module enabled on the campaign for that system (enabled_modules): the Foundry bridge's rules
        step writes them in a pack's shape (test, skill ranks, difficulties, characteristics, skills,
        and character creation). None when no enabled module of the system has rules."""
        for module in self.enabled_modules(campaign):
            rules = getattr(module, "rules", None)
            if rules and str(getattr(module, "game_system_id", "") or "") == str(system.id) and rules.get("test"):
                return {**rules, "system": system.slug}
        return None

    def _pack_rule(self, campaign: Any, key: str) -> Any:
        """One rule of the campaign's pack; none where the system has no pack or the pack no such rule."""
        try:
            return self._pack_for(campaign).get(key)
        except HTTPException:
            return None

    def _pack_for(self, campaign: Any) -> dict[str, Any]:
        """The rules pack of the campaign's game system, or a 422 saying it has none."""
        system_id = self.system_id_of(campaign)
        system = None if system_id is None else self._get(GameSystemManager, "GameSystemModel", system_id)
        pack = None if system is None or not system.slug else load_pack(system.slug)
        if pack is None and system is not None:
            pack = self._module_pack(campaign, system)
        if pack is None:
            raise HTTPException(
                status_code=422,
                detail={"message": "This campaign's game system has no rules pack yet; use a check instead"},
            )
        return pack

    def test_options_for(self, body: TestOptionsRequest) -> TestOptionsOut:
        """What a test can name for this character: the pack's characteristics, skills (with
        whether each can be attempted untrained) and difficulties, for a dice tray to offer."""
        person, campaign, gm = self._character(body.person_id)
        pack = self._pack_for(campaign)
        difficulties = pack["difficulties"]
        return TestOptionsOut(
            person_id=person.id,
            system=pack["system"],
            characteristics=[
                TestOptionOut(slug=one["slug"], name=one["name"], short=one.get("short"))
                for one in pack["characteristics"]
            ],
            skills=[
                TestOptionOut(
                    slug=one["slug"],
                    name=one["name"],
                    characteristic=one["characteristic"],
                    untrainable=bool(one.get("specialist")),
                    specialisations=(
                        sorted(
                            {
                                row.specialisation.strip()
                                for row in self._skill_rows(person.id, one, campaign, gm)
                                if getattr(row, "specialisation", None)
                            },
                            key=str.casefold,
                        )
                        if one.get("specialist")
                        else []
                    ),
                )
                for one in pack["skills"]
            ],
            tools=[TestOptionOut(slug=one["slug"], name=one["name"], characteristic=one["ability"]) for one in pack.get("tools") or []],
            difficulties=[
                DifficultyOut(slug=slug, modifier=0, dc=value)
                if pack["test"]["kind"] == "d20-over"
                else DifficultyOut(slug=slug, modifier=value)
                for slug, value in difficulties.items()
                if slug not in ("default", "cite")
            ],
            default_difficulty=difficulties["default"],
            has_sheet=self._has_sheet(person.id, pack, campaign, gm),
            test_kind=str(pack["test"].get("kind", "d100-under")),
            inspiration=self._inspiration(person.id, pack.get("inspiration")),
        )

    def sheet_for(self, body: SheetRequest) -> SheetOut:
        """A character's sheet, read-only: their characteristics, skills (rank and specialisation),
        resources (wounds, fate…), origin steps, other abilities (talents, traits, powers, feats) and
        owned gear. For the campaign's GM or the character's own player; a player never sees a trait
        they couldn't read themselves (a GM's secret)."""
        person, campaign, gm = self._character(body.person_id)
        system_id = self.system_id_of(campaign)
        system = None if system_id is None else self._get(GameSystemManager, "GameSystemModel", system_id)
        sections: dict[str, list[SheetEntry]] = {"characteristics": [], "skills": [], "resources": [], "origins": [], "abilities": []}
        rows = [row for row in self._trusted(PersonTraitManager).list(person_id=person.id) if _live(row) and row.trait_id is not None]
        # The sheet's traits in one list, not a read each (10 to 29 of them).
        traits = self._by_id(TraitManager, (row.trait_id for row in rows))
        for row in rows:
            trait = traits.get(str(row.trait_id))
            if trait is None:
                continue
            if not gm and getattr(trait, "campaign_id", None) is not None and not self._readable(TraitManager, trait.id):
                continue
            kind = trait.kind or ""
            entry = SheetEntry(
                trait_id=trait.id,
                slug=trait.slug,
                name=trait.name or "",
                kind=kind or None,
                value=None if row.value is None else float(row.value),
                rank=None if row.rank is None else int(row.rank),
                specialisation=getattr(row, "specialisation", None),
            )
            section = (
                "characteristics"
                if kind in SHEET_CHARACTERISTICS
                else "skills"
                if kind in ("skill", "save", "tool")
                else "resources"
                if kind == "resource"
                else "origins"
                if kind in SHEET_ORIGINS
                else "abilities"
            )
            sections[section].append(entry)
        for entries in sections.values():
            entries.sort(key=lambda one: (one.name.casefold(), (one.specialisation or "").casefold()))
        gear = self._gear(person.id)
        state = None
        try:
            from zephyrex.extensions.rpg_combat.Recovery import Recovery  # type: ignore[import-not-found]
        except ImportError:
            pass  # no rpg_combat: no lasting state to show
        else:
            state = Recovery(self.model_registry, campaign).state(person.id)
        return SheetOut(
            person_id=person.id,
            name=getattr(person, "name", None),
            system=None if system is None else system.slug,
            has_sheet=any(one.value is not None for one in sections["characteristics"]),
            gear=gear,
            state=state,
            inspiration=self._inspiration(person.id, self._pack_rule(campaign, "inspiration")),
            **sections,
        )

    def _gear(self, person_id: str) -> list[SheetItem]:
        """What the character carries (_gear_of)."""
        return self._gear_of([str(person_id)]).get(str(person_id), [])

    def _gear_of(self, person_ids: list[str]) -> dict[str, list[SheetItem]]:
        """What each character carries: the wiki's items_carried (its carry rows, and gear owned that
        lies nowhere), asked once for all, else, on a wiki without it, the instances they own."""
        from zephyrex.extensions.AbstractExtensionProvider import loaded_ability

        call = loaded_ability(self.model_registry, "rpg_core", "items_carried")
        if call is not None:
            answer = call(self.model_registry, str(env("SYSTEM_ID")), person_ids=person_ids)
            if hasattr(answer, "__await__"):
                from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run

                answer = _cache_sync_run(answer)
            return {
                str(person_id): [
                    SheetItem(id=str(one["item_instance_id"]), item_id=one.get("item_id"), name=one.get("name") or None, quantity=int(one.get("quantity") or 1))
                    for one in carried
                ]
                for person_id, carried in ((answer or {}).get("items") or {}).items()
            }
        return {person_id: self._gear_owned(person_id) for person_id in person_ids}

    def _gear_owned(self, person_id: str) -> list[SheetItem]:
        """The item instances a character owns (a wiki without items_carried)."""
        items = self._trusted(ItemManager)
        gear = []
        for instance in self._trusted(ItemInstanceManager).list(owner_person_id=person_id):
            try:
                item_name = None if instance.item_id is None else items.get(id=instance.item_id).name
            except HTTPException:
                item_name = None
            gear.append(SheetItem(id=instance.id, item_id=instance.item_id, name=item_name, quantity=int(instance.quantity or 1)))
        return gear

    def _has_sheet(self, person_id: str, pack: dict[str, Any], campaign: Any, gm: bool) -> bool:
        """Whether the character holds a value for any of the pack's characteristics."""
        for one in pack["characteristics"]:
            try:
                trait = self._trait_for(stat_name(one["name"]), campaign, gm)
            except HTTPException:
                continue
            if any(row.value is not None and _live(row) for row in self._person_rows(person_id, trait.id)):
                return True
        return False

    def _level(self, person_id: str, campaign: Any, gm: bool) -> Optional[int]:
        """The character's level (a Level trait), for a d20 pack's Proficiency Bonus; none without one."""
        try:
            trait = self._trait_for(stat_name("Level"), campaign, gm)
        except HTTPException:
            return None
        values = self._person_values(person_id, trait.id)
        return int(max(values)) if values else None

    def _d20_test(
        self, body: TestRequest, person: Any, campaign: Any, gm: bool, pack: dict[str, Any],
        skill: Optional[dict[str, Any]], trait: Any, rank: Optional[int], no_sheet: bool,
        preset: Optional[list[int]] = None,
    ) -> TestOut:
        """A D20 Test (a d20-over pack: the 5e SRD): ability modifier, Proficiency Bonus by level when
        proficient, against the difficulty's DC; a character with no score tests at the pack's human
        average, flagged no_sheet."""
        if no_sheet:
            score = float(pack["test"]["no_sheet_score"])
            stat = StatOut(name=stat_name(trait.name or ""), trait_id=trait.id, base=score, value=score, steps=[])
        else:
            stat = self._resolve(person.id, trait, [], self._worn_items(person.id), gm)
        die = int(pack["test"].get("die", 20))
        rolls = [live_draw(die)]
        if body.advantage is not None:
            rule = pack["test"].get("advantage")
            if not rule:
                raise HTTPException(status_code=422, detail={"message": f"{pack['system']}'s test has no {body.advantage}"})
            rolls = [live_draw(die) for _ in range(int(rule["dice"]))]
        if preset is not None:
            rolls = list(preset)  # a spent inspiration's reroll: the dice as they now stand
        kept = rolls[0]
        if body.advantage is not None:
            kept = max(rolls) if pack["test"]["advantage"][body.advantage] == "higher" else min(rolls)
        try:
            outcome = d20_test(
                pack,
                score=None if no_sheet else stat.value,
                roll=kept,
                skill_rank=rank,
                level=self._level(person.id, campaign, gm) if rank else None,
                difficulty=body.difficulty,
                modifiers=body.modifiers,
            )
        except TestError as error:
            raise HTTPException(status_code=422, detail={"message": str(error)}) from error
        return TestOut(
            person_id=person.id,
            system=pack["system"],
            name=body.name,
            specialisation=None,
            kind=("tool" if "ability" in skill else "skill") if skill else "characteristic",
            characteristic=stat,
            skill_rank=rank,
            trained=skill is None or rank is not None,
            target=outcome.target,
            roll=outcome.roll,
            success=outcome.success,
            degrees=None,
            natural=None,
            steps=outcome.steps,
            mechanic="d20",
            natural_roll=kept if kept in (1, die) else None,
            total=outcome.total,
            test_kind="d20-over",
            no_sheet=no_sheet,
            advantage=body.advantage,
            rolls=rolls,
        )

    def test_for(self, body: TestRequest) -> TestOut:
        """A test, remembered as the character's latest where their pack has inspiration (a spent one
        rerolls a die of it), with the inspiration they hold."""
        out = self._test_for(body)
        person, campaign, _ = self._character(body.person_id)
        return self._remembered(person, self._pack_for(campaign), body, out)

    def _remembered(self, person: Any, pack: dict[str, Any], body: TestRequest, out: TestOut) -> TestOut:
        rule = pack.get("inspiration")
        if not rule:
            return out
        out.test_id = str(uuid.uuid4())
        last = {"id": out.test_id, "request": body.model_dump(), "rolls": out.rolls, "roll": out.roll}
        self._write_state(person.id, last_test=json.dumps(last))
        out.inspiration = self._inspiration(person.id, rule)
        return out

    def _state_row(self, person_id: str) -> Any | None:
        states = self._trusted(DiceStateManager)
        rows = list(states.list(person_id=person_id))
        return rows[0] if rows else None

    def _write_state(self, person_id: str, **values: Any) -> Any:
        states = self._trusted(DiceStateManager)
        row = self._state_row(person_id)
        if row is None:
            return states.create(person_id=person_id, **values)
        return states.update(id=row.id, **values)

    def stat_block_of(self, person_id: str, pack: dict[str, Any]) -> Optional[dict[str, Any]]:
        """The pack's stat block the character's sheet was built from (npc_sheet), if any."""
        row = self._state_row(person_id)
        slug = getattr(row, "stat_block", None) if row is not None else None
        return next((one for one in (pack.get("npcs") or {}).get("blocks") or [] if one["slug"] == slug), None) if slug else None

    def _inspiration(self, person_id: str, rule: Optional[dict[str, Any]]) -> Optional[InspirationOut]:
        """The character's inspiration under the pack's rule; none where the pack has none."""
        if not rule:
            return None
        row = self._state_row(person_id)
        held = int(getattr(row, "inspiration", 0) or 0) if row is not None else 0
        return InspirationOut(
            name=rule["name"],
            held=held,
            max=int(rule.get("max", 1)),
            reason=getattr(row, "inspiration_reason", None) if row is not None else None,
            can_spend=held > 0 and bool(getattr(row, "last_test", None)),
            rule="Reroll any one die just rolled; the new roll stands" if rule.get("spend") == "reroll_die" else str(rule.get("spend")),
            cite=rule.get("cite"),
        )

    def grant_inspiration_for(self, person_id: str, reason: Optional[str]) -> GrantInspirationOut:
        """Give a player character inspiration (the campaign's GM, or the server for them): once, so a
        grant while held gives nothing more (``already``; the SRD's rule: it's lost unless given to a
        player character who lacks it). A pack without inspiration grants nothing (``pack_has_it``)."""
        person, campaign, gm = self._character(person_id)
        if not gm:
            raise _not_found("PersonModel")
        rule = self._pack_for(campaign).get("inspiration")
        if not rule:
            return GrantInspirationOut(person_id=person.id, pack_has_it=False, reason=reason)
        if rule.get("who") == "pc" and getattr(person, "kind", None) != "pc":
            raise HTTPException(status_code=422, detail={"message": f"{rule['name']} is a player character's: {person.name or 'this character'} isn't one"})
        row = self._state_row(person.id)
        held = int(getattr(row, "inspiration", 0) or 0) if row is not None else 0
        if held >= int(rule.get("max", 1)):
            return GrantInspirationOut(
                person_id=person.id, pack_has_it=True, already=True, inspiration=self._inspiration(person.id, rule), reason=reason
            )
        self._write_state(person.id, inspiration=held + 1, inspiration_reason=(reason or "")[:500] or None)
        return GrantInspirationOut(person_id=person.id, pack_has_it=True, granted=True, inspiration=self._inspiration(person.id, rule), reason=reason)

    def spend_inspiration_for(self, person_id: str, test_id: str, die: Optional[int] = None) -> TestOut:
        """Spend a held inspiration on the character's latest test (the GM or their player): one die
        of it rerolled (``die``, an index into its rolls; the kept one when none), and the new roll
        stands; the test is decided again with the dice as they now stand."""
        person, campaign, _ = self._character(person_id)
        pack = self._pack_for(campaign)
        rule = pack.get("inspiration")
        if not rule:
            raise HTTPException(status_code=422, detail={"message": f"{pack['system']} has no inspiration"})
        row = self._state_row(person.id)
        held = int(getattr(row, "inspiration", 0) or 0) if row is not None else 0
        if held < 1:
            raise HTTPException(status_code=422, detail={"message": f"{person.name or 'This character'} has no {rule['name']} to spend"})
        last = json.loads(row.last_test) if getattr(row, "last_test", None) else None
        if not last or last.get("id") != test_id:
            raise HTTPException(
                status_code=422, detail={"message": f"{rule['name']} rerolls a die just rolled: that test isn't {person.name or 'the character'}'s latest"}
            )
        rolls = [int(one) for one in last["rolls"]]
        index = rolls.index(int(last["roll"])) if die is None else die
        if not 0 <= index < len(rolls):
            raise HTTPException(status_code=422, detail={"message": f"That test rolled {len(rolls)} dice: name one from 0 to {len(rolls) - 1}"})
        body = TestRequest(**last["request"])
        sides = int(pack["test"].get("die", 20)) if pack["test"]["kind"] == "d20-over" else 100
        was, now = rolls[index], live_draw(sides)
        rolls[index] = now
        out = self._test_for(body, preset=rolls)
        # Spent, and that test is done with: it can't be rerolled again on the same inspiration.
        self._write_state(person.id, inspiration=held - 1, last_test=None)
        out.rerolled = {"die": index, "was": was, "now": now, "rule": rule.get("cite")}
        out.inspiration = self._inspiration(person.id, rule)
        return out

    def roll_chance_for(self, campaign_id: str, chance: int, label: str, person_id: Optional[str] = None) -> ChanceOut:
        """A d100 luck roll at ``chance`` percent, on the server: the campaign's GM, or a
        character's own player when the roll is that character's. Anyone else, a character from
        another campaign, or a campaign that isn't there gets the same 404."""
        if isinstance(chance, bool) or not isinstance(chance, int) or not 1 <= chance <= 99:
            raise HTTPException(status_code=422, detail={"message": "A chance is a whole percent from 1 to 99"})
        campaign = self._get(CampaignManager, "CampaignModel", campaign_id)
        if getattr(campaign, "deleted_at", None) is not None:
            raise _not_found("CampaignModel")
        requester = str(self.requester.id)
        gm = requester in {
            str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner
        } | {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}
        who = None
        if person_id:
            person = self._get(PersonManager, "PersonModel", person_id)
            if str(getattr(person, "campaign_id", None)) != str(campaign.id) or (not gm and requester not in self._players_of(person)):
                raise _not_found("PersonModel")
            who = person.name or "Someone"
        elif not gm:
            raise _not_found("CampaignModel")
        roll = live_draw(100)
        success = roll <= chance
        what = " ".join((label or "").split())[:200]
        luck = f"luck ({what})" if what else "luck"
        text = f"{who + ': ' + luck if who else luck[0].upper() + luck[1:]}, {chance}%. Rolled {roll}: {'luck' if success else 'no luck'}."
        return ChanceOut(roll=roll, chance=chance, success=success, text=text)

    def _test_for(self, body: TestRequest, preset: Optional[list[int]] = None) -> TestOut:
        """A test under the campaign's system pack (d100 roll-under with degrees, or a d20-over test),
        rolled on the server: the characteristic resolved as a check resolves a stat, plus the
        skill's rank, the difficulty and the modifiers."""
        person, campaign, gm = self._character(body.person_id)
        pack = self._pack_for(campaign)
        skills = {one["slug"]: one for one in pack["skills"]}
        # A tool check (Zephyrex RPG scen203: a rogue's lock-pick was a plain Dexterity check): the tool's
        # ability, and its Proficiency Bonus where the sheet holds the tool (rpg_traits 009), read as a
        # skill's rank is.
        tools = {one["slug"]: {**one, "characteristic": one["ability"], "specialist": False} for one in pack.get("tools") or []}
        characteristics = {one["slug"]: one for one in pack["characteristics"]}
        skill = skills.get(body.name) or tools.get(body.name)
        characteristic = characteristics.get(skill["characteristic"] if skill else body.name)
        if characteristic is None:
            raise HTTPException(
                status_code=422, detail={"message": f"{pack['system']} has no characteristic or skill {body.name!r}"}
            )
        specialist = bool(skill and skill["specialist"])
        if specialist and not _same(body.specialisation):
            raise HTTPException(
                status_code=422,
                detail={"message": f"Name which {skill['name']} this is, e.g. {skill['name']} (Stars)"},
            )
        if not specialist and body.specialisation:
            raise HTTPException(status_code=422, detail={"message": f"{body.name} has no specialisations"})
        trait = self._trait_for(stat_name(characteristic["name"]), campaign, gm)
        rank = None if skill is None else self._skill_rank(person.id, skill, campaign, gm, body.specialisation)
        no_sheet = not self._person_values(person.id, trait.id)
        if pack["test"]["kind"] == "d20-over":
            return self._d20_test(body, person, campaign, gm, pack, skill, trait, rank, no_sheet, preset)
        if body.advantage is not None:
            raise HTTPException(status_code=422, detail={"message": f"{pack['system']}'s test has no {body.advantage}"})
        if no_sheet and pack["test"].get("no_sheet_score") is None:
            # The pack's rulebook states no average to test a sheetless character at (not every rulebook does):
            # a value is needed, never a made-up number.
            raise HTTPException(
                status_code=422,
                detail={
                    "message": f"{person.name or 'This character'} has no {characteristic['name']}, and "
                    f"{pack['system']} states no average to test at: give them a {characteristic['name']} value"
                },
            )
        stat = self._resolve(person.id, trait, [], self._worn_items(person.id), gm)
        trained = skill is None or rank is not None
        try:
            outcome = percentile_test(
                pack,
                characteristic=round(stat.value),
                roll=live_draw(100) if preset is None else preset[0],
                skill_rank=rank,
                trained=trained,
                specialist=specialist,
                difficulty=body.difficulty,
                modifiers=body.modifiers,
            )
        except TestError as error:
            raise HTTPException(status_code=422, detail={"message": str(error)}) from error
        return TestOut(
            person_id=person.id,
            system=pack["system"],
            name=body.name,
            specialisation=body.specialisation.strip() if specialist and body.specialisation else None,
            kind="skill" if skill else "characteristic",
            characteristic=stat,
            skill_rank=rank,
            trained=trained,
            target=outcome.target,
            roll=outcome.roll,
            success=outcome.success,
            degrees=outcome.degrees,
            natural=outcome.natural,
            steps=outcome.steps,
            rolls=[outcome.roll],
        )

    def initiative_for(self, body: InitiativeRequest) -> InitiativeOut:
        """A character's initiative under the campaign's system pack, rolled on the server: the
        pack's dice plus the bonus of its characteristic (a percentile pack: 1d10 + a characteristic's
        tens). ``value`` is the characteristic itself, which breaks ties."""
        person, campaign, gm = self._character(body.person_id)
        pack = self._pack_for(campaign)
        rule = pack.get("initiative")
        if rule is None:
            raise HTTPException(
                status_code=422, detail={"message": f"{pack['system']}'s pack has no initiative rule yet"}
            )
        names = {one["slug"]: one["name"] for one in pack["characteristics"]}
        trait = self._trait_for(stat_name(names[rule["characteristic"]]), campaign, gm)
        if not self._person_values(person.id, trait.id):
            average = pack["test"].get("no_sheet_score")
            if average is None:
                # No value to read a bonus from, and no average the rulebook states: the GM sets it.
                raise HTTPException(
                    status_code=422,
                    detail={"message": f"{person.name or 'This character'} has no {names[rule['characteristic']]} to roll initiative with"},
                )
            stat = StatOut(name=stat_name(trait.name or ""), trait_id=trait.id, base=float(average), value=float(average), steps=[])
        else:
            stat = self._resolve(person.id, trait, [], self._worn_items(person.id), gm)
        rolled = self.roll_formula(rule["dice"])
        bonus = initiative_bonus(stat.value, rule["bonus"])
        return InitiativeOut(
            person_id=person.id,
            system=pack["system"],
            dice=rule["dice"],
            roll=int(rolled.total),
            characteristic=rule["characteristic"],
            value=stat.value,
            bonus=bonus,
            total=int(rolled.total) + bonus,
        )

    @custom_route(
        method="POST",
        path="/roll",
        input_model=RollEnvelope,
        output_model=RollResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="Roll a formula on the server (A21)",
    )
    def roll_route(self, body: RollEnvelope) -> RollResultEnvelope:
        return RollResultEnvelope(roll=self.roll_formula(body.roll.formula))

    @custom_route(
        method="POST",
        path="/check",
        input_model=CheckEnvelope,
        output_model=CheckResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="Roll a check for a character, their @stats resolved from their traits (A21)",
    )
    def check_route(self, body: CheckEnvelope) -> CheckResultEnvelope:
        return CheckResultEnvelope(check=self.check_for(body.check))

    @custom_route(
        method="POST",
        path="/test",
        input_model=TestEnvelope,
        output_model=TestResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="Roll a test under the campaign's system pack (d100 with degrees, or a d20 test)",
    )
    def test_route(self, body: TestEnvelope) -> TestResultEnvelope:
        return TestResultEnvelope(test=self.test_for(body.test))

    @custom_route(
        method="POST",
        path="/sheet",
        input_model=SheetEnvelope,
        output_model=SheetResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="A character's sheet, read-only: characteristics, skills, resources, origins, abilities and gear",
    )
    def sheet_route(self, body: SheetEnvelope) -> SheetResultEnvelope:
        return SheetResultEnvelope(sheet=self.sheet_for(body.sheet))

    @custom_route(
        method="POST",
        path="/test-options",
        input_model=TestOptionsEnvelope,
        output_model=TestOptionsResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="What a test can name for a character under the campaign's system pack (a dice tray's choices)",
    )
    def test_options_route(self, body: TestOptionsEnvelope) -> TestOptionsResultEnvelope:
        return TestOptionsResultEnvelope(options=self.test_options_for(body.options))

    @custom_route(
        method="POST",
        path="/initiative",
        input_model=InitiativeEnvelope,
        output_model=InitiativeResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Dice",),
        summary="Roll a character's initiative under the campaign's system pack (its dice plus a characteristic's bonus)",
    )
    def initiative_route(self, body: InitiativeEnvelope) -> InitiativeResultEnvelope:
        return InitiativeResultEnvelope(initiative=self.initiative_for(body.initiative))


def _copy_on_instantiate(model_registry: Any, requester_id: str, source_id: str, made_id: str, id_map: dict[str, str]) -> None:
    """The wiki's start (a playthrough of a scenario) copies which stat block each copied person's sheet
    was built from, so combat still finds the block's own attacks, Multiattack and immunities.
    Inspiration and the last test are the scenario's own play and aren't copied."""
    from zephyrex.logic.AbstractLogicManager.models import FieldComparison

    states = DiceStateManager.trusted(model_registry)
    people = sorted(str(one) for one in id_map if str(one) != str(source_id))
    if not people:
        return
    for row in list(states.list(filters=[FieldComparison(states.Model, "person_id", "in", people)]) or []):
        if row.stat_block:
            states.create(person_id=id_map[str(row.person_id)], stat_block=row.stat_block)


def register_copy(model_registry: Any) -> bool:
    """The copy above registered with the wiki's register_instantiate_hook; twice is a no-op. False when
    the wiki offers none."""
    from zephyrex.extensions.AbstractExtensionProvider import loaded_ability

    register = loaded_ability(model_registry, "rpg_core", "register_instantiate_hook")
    if register is None:
        return False
    register(model_registry, str(env("ROOT_ID")), _copy_on_instantiate)
    return True
