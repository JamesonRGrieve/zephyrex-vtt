# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_dice extension: the referee's dice, as routes (BLL_RPGDice) and as abilities a framework agent
calls (the AI GM's ``roll`` and ``check``, A21): mechanics come from here, never from a model."""

from typing import Any, ClassVar, Literal, Optional

from zephyrex.extensions.AbstractExtensionProvider import AbstractStaticExtension, ability, backend_selector, loaded_ability
from zephyrex.extensions.rpg_dice.BLL_RPGDice import InitiativeRequest, SheetRequest, TestOptionsRequest, TestRequest, CheckRequest, DiceManager
from zephyrex.lib.Dependencies import Dependencies, EXT_Dependency
from zephyrex.lib.OffLoop import off_loop


class RPGDiceExtension(AbstractStaticExtension):
    name: ClassVar[str] = "rpg_dice"
    version: ClassVar[str] = "0.1.0"
    description: ClassVar[str] = "Dice notation, roll tables, and rolls and checks made on the server"
    dependencies: ClassVar[Dependencies] = Dependencies(
        [
            EXT_Dependency(
                name="rpg_traits",
                friendly_name="Rpg Traits",
                optional=False,
                reason="Checks resolve a character's stats from their traits",
            ),
            EXT_Dependency(
                name="rpg_core",
                friendly_name="Rpg Core",
                optional=False,
                reason="A check's access rule reads the campaign's GM and the character's player",
            ),
            EXT_Dependency(
                name="rpg_modules",
                friendly_name="Rpg Modules",
                optional=False,
                reason="A test names the traits of the content modules enabled on the campaign",
            ),
            EXT_Dependency(
                name="world_inventory",
                friendly_name="World Inventory",
                optional=False,
                reason="Items a character wears count toward their stats",
            ),
            EXT_Dependency(
                name="world_spatial",
                friendly_name="World Spatial",
                optional=False,
                reason="A worn item sits in a character's equipment-slot or body-part location",
            ),
        ]
    )

    @classmethod
    def on_start(cls) -> None:
        """A playthrough started from a scenario keeps which stat block each NPC's sheet was built from
        (BLL_RPGDice.register_copy)."""
        from zephyrex.extensions.rpg_dice.BLL_RPGDice import register_copy
        from zephyrex.lib.Logging import logger
        from zephyrex.pydantic2.registry import ModelRegistry

        try:
            registry = ModelRegistry.attached()
            if registry is not None and not register_copy(registry):
                logger.warning("rpg_dice: the wiki offers no instantiate hook; stat blocks aren't copied on start")
        except Exception as error:  # the copy is extra: the app boots without it
            logger.warning(f"rpg_dice: no copy on instantiate: {error}")

    @classmethod
    @backend_selector
    def backend_for(cls, ability_name: str, arguments: dict[str, Any]) -> Optional[str]:
        """Which backend serves this call (the operator's framework selector, sf 72f51160): the
        campaign's, as the wiki says (by campaign_id or a person's), for a campaign kept in an external tabletop; None (this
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
    def dice(cls, requester_id: str) -> DiceManager:
        manager: DiceManager = cls.as_requester(DiceManager, requester_id)
        return manager

    @classmethod
    @ability("roll")
    @off_loop
    def roll(cls, requester_id: str, formula: str) -> dict[str, Any]:
        """Roll dice notation on the server (e.g. ``2d20kh1 + 3``): the total and every die."""
        return cls.dice(requester_id).roll_formula(formula).model_dump()

    @classmethod
    @ability("check")
    @off_loop
    def check(
        cls,
        requester_id: str,
        person_id: str,
        formula: str,
        target: Optional[float] = None,
        compare: str = ">=",
        qualifiers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Roll a check for a character: ``@stat`` in the formula is their resolved trait (e.g.
        ``1d20 + @dexterity`` against 15, or ``1d100`` at or under ``@weapon_skill`` with ``<=``).
        The result says whether it succeeded, by how much, and why each stat is what it is."""
        body = CheckRequest(
            person_id=person_id, formula=formula, target=target, compare=compare, qualifiers=qualifiers or []
        )
        return cls.dice(requester_id).check_for(body).model_dump()

    @classmethod
    @ability("test")
    @off_loop
    def test(
        cls,
        requester_id: str,
        person_id: str,
        name: str,
        difficulty: Optional[str] = None,
        modifiers: Optional[list[int]] = None,
        specialisation: Optional[str] = None,
        advantage: Optional[Literal["advantage", "disadvantage"]] = None,
    ) -> dict[str, Any]:
        """Roll a test under the campaign's system pack, on the server: ``name`` is a characteristic
        or skill slug (as test_options lists them), ``difficulty`` one of the pack's (its default when
        none), ``modifiers`` extra +/- numbers, ``specialisation`` which one of a specialist skill
        (lore: "Stars"; required for those), ``advantage`` "advantage" or "disadvantage" where the pack
        has them (5e: two d20s, the higher or lower kept; every die is in ``rolls``). The result has the target,
        the roll, success, the degrees of success or failure, a natural 1 or 100, and how the target
        was reached. For the campaign's GM or the character's own player."""
        body = TestRequest(
            person_id=person_id,
            name=name,
            difficulty=difficulty,
            modifiers=modifiers or [],
            specialisation=specialisation,
            advantage=advantage,
        )
        return cls.dice(requester_id).test_for(body).model_dump()

    @classmethod
    @ability("initiative")
    @off_loop
    def initiative(cls, requester_id: str, person_id: str) -> dict[str, Any]:
        """Roll a character's initiative under the campaign's system pack, on the server (a percentile
        pack: 1d10 + a characteristic's tens; 5e: a Dexterity check): the roll, the bonus, the total,
        and the characteristic's value, which breaks ties. For the campaign's GM or the character's
        own player."""
        return cls.dice(requester_id).initiative_for(InitiativeRequest(person_id=person_id)).model_dump()

    @classmethod
    @ability("test_options")
    @off_loop
    def test_options(cls, requester_id: str, person_id: str) -> dict[str, Any]:
        """What a test can name for this character under the campaign's system pack: its
        characteristics, its skills (and which can't be attempted untrained) and its difficulties.
        For the campaign's GM or the character's own player."""
        return cls.dice(requester_id).test_options_for(TestOptionsRequest(person_id=person_id)).model_dump()

    @classmethod
    @ability("character_sheet")
    @off_loop
    def character_sheet(cls, requester_id: str, person_id: str) -> dict[str, Any]:
        """A character's sheet, read-only: characteristics, skills (rank and specialisation),
        resources (wounds, fate…), origin steps, other abilities and owned gear, with has_sheet false
        when they have no characteristics yet. For the campaign's GM or the character's own player."""
        return cls.dice(requester_id).sheet_for(SheetRequest(person_id=person_id)).model_dump()

    @classmethod
    @ability("people_now")
    @off_loop
    def people_now(cls, requester_id: str, person_ids: list[str]) -> dict[str, Any]:
        """Several characters' present state in one read (at most 100): {person_id: {hp, hp_max,
        conditions, gear: [{name, quantity}]}}, each as character_sheet has it; hp and hp_max are
        null with no hit points on record. Under character_sheet's rule (the campaign's GM or the
        character's own player); a person the requester can't read, or in no campaign, is left out."""
        return {key: one.model_dump() for key, one in cls.dice(requester_id).people_now(person_ids).items()}

    @classmethod
    @ability("grant_inspiration")
    @off_loop
    def grant_inspiration(cls, requester_id: str, person_id: str, reason: Optional[str] = None) -> dict[str, Any]:
        """Give a player character inspiration under the campaign's pack (srd-5e: Heroic Inspiration,
        at most one; the operator, 2026-11-30: inspiration for excellent in-canon roleplay), with why.
        Idempotent: a grant while held gives nothing more (``already``: the SRD's rule is that it's
        lost unless given to a player character who lacks it). A pack without inspiration grants
        nothing (``pack_has_it`` false). Returns {person_id, pack_has_it, granted, already,
        inspiration: {name, held, max, reason, can_spend, rule, cite}, reason}. The campaign's GM only."""
        return cls.dice(requester_id).grant_inspiration_for(person_id, reason).model_dump()

    @classmethod
    @ability("spend_inspiration")
    @off_loop
    def spend_inspiration(cls, requester_id: str, person_id: str, test_id: str, die: Optional[int] = None) -> dict[str, Any]:
        """Spend the character's inspiration on their latest test (``test_id``, as ``test`` returned
        it): one die rerolled on the server (``die``, an index into its ``rolls``; the kept die when
        none) and the new roll stands, as the SRD's Heroic Inspiration says; the test is decided again
        with the dice as they now stand. Returns the test as ``test`` does, with ``rerolled``: {die,
        was, now} and the inspiration left. Only the latest test, once. The campaign's GM or the
        character's own player."""
        return cls.dice(requester_id).spend_inspiration_for(person_id, test_id, die).model_dump()

    @classmethod
    @ability("roll_chance")
    @off_loop
    def roll_chance(
        cls, requester_id: str, campaign_id: str, chance: int, label: str, person_id: Optional[str] = None
    ) -> dict[str, Any]:
        """A luck roll on the server (the operator, 2026-12-03: an item nobody modelled that might be
        there; the decision gives the chance, the dice decide): a d100, a success at or under
        ``chance`` (a whole percent, 1 to 99; anything else is 422). ``label`` says what is being
        hoped for ("coins on the table"); ``person_id`` whose luck it is. Returns {roll, chance,
        success, text}, ``text`` the roll as a line ("Fennick Quill: luck (coins on the table), 25%.
        Rolled 42: no luck."). The campaign's GM, or the character's own player for their roll."""
        return cls.dice(requester_id).roll_chance_for(campaign_id, chance, label, person_id).model_dump()

    @classmethod
    @ability("roll_location_loot")
    @off_loop
    def roll_location_loot(cls, requester_id: str, campaign_id: str, dry_run: bool = False) -> dict[str, Any]:
        """Generated loot at every location of a campaign, rolled once a playthrough (call it after a
        start's copy): the pack's homebrew table over the SRD's own (srd-5e, the operator's rule of
        2026-11-29: a Trinket always, trade goods 1 in 2, a magic item 1 in 10 of the rarity the
        campaign's starting level gives, and d6 × 10 × starting level gp). What is rolled lies at the
        location as the wiki's item instances (items_at shows it, take_item takes it); authored loot
        is never touched; a location already rolled is skipped. A trade good or magic item the wiki
        has no item for is a gap, not invented. ``dry_run`` rolls and reports, placing nothing (and a
        later real run rolls afresh). Returns {campaign_id, level, dry_run, homebrew, rolled:
        [{location_id, name, items: [{name, quantity, kind, item_instance_id}], coins, gaps}],
        already_rolled}. The campaign's GM only."""
        from fastapi import HTTPException

        from zephyrex.extensions.rpg_dice.BLL_RPGDice import CampaignManager, live_draw
        from zephyrex.extensions.rpg_dice.Loot import LocationLoot
        from zephyrex.lib.Environment import env

        dice = cls.dice(requester_id)
        try:
            campaign = CampaignManager.trusted(dice.model_registry).get(id=campaign_id)
        except HTTPException as error:
            raise HTTPException(status_code=404, detail={"message": "Request searched CampaignModel and could not find the required record."}) from error
        owners = {str(one) for one in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if one}
        if getattr(campaign, "deleted_at", None) is not None or (
            str(requester_id) not in owners and str(requester_id) not in {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}
        ):
            raise HTTPException(status_code=404, detail={"message": "Request searched CampaignModel and could not find the required record."})
        return LocationLoot(dice.model_registry, requester_id, campaign, dice._pack_for(campaign), live_draw).roll_all(dry_run)
