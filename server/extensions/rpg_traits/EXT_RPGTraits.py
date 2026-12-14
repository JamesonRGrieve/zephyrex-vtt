# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_traits extension definition: traits, and the ``check_requirements`` ability (a plot hook's
state for the campaign's party, its character checks decided by the traits they hold)."""

from typing import Any, ClassVar

from zephyrex.extensions.AbstractExtensionProvider import AbstractStaticExtension, ability
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager
from zephyrex.extensions.rpg_traits.Party import PartyChecks
from zephyrex.lib.Dependencies import Dependencies, EXT_Dependency
from zephyrex.lib.OffLoop import off_loop


class RPGTraitsExtension(AbstractStaticExtension):
    name: ClassVar[str] = "rpg_traits"
    version: ClassVar[str] = "0.1.0"
    description: ClassVar[str] = "Traits, how they derive from one another, and each character's values"
    dependencies: ClassVar[Dependencies] = Dependencies(
        [
            EXT_Dependency(
                name="rpg_systems",
                friendly_name="Rpg Systems",
                optional=False,
                reason="A trait belongs to a game system",
            ),
            EXT_Dependency(
                name="rpg_core",
                friendly_name="Rpg Core",
                optional=False,
                reason="A trait may belong to a campaign, and its values to a character",
            ),
            EXT_Dependency(
                name="genealogy",
                friendly_name="Genealogy",
                optional=False,
                reason="A character's values are on genealogy's persons",
            ),
            EXT_Dependency(
                name="world_narrative",
                friendly_name="World Narrative",
                optional=False,
                reason="Plot hooks, whose character checks the party's traits decide",
            ),
        ]
    )

    @classmethod
    def on_start(cls) -> None:
        """A playthrough started from a scenario gets the scenario's traits and sheets: the copy registered with
        the wiki's register_instantiate_hook (BLL_RPGTraits.register_copy)."""
        from zephyrex.extensions.rpg_traits.BLL_RPGTraits import register_copy
        from zephyrex.lib.Logging import logger
        from zephyrex.pydantic2.registry import ModelRegistry

        try:
            registry = ModelRegistry.attached()
            if registry is not None and not register_copy(registry):
                logger.warning("rpg_traits: the wiki offers no instantiate hook; traits and sheets aren't copied on start")
        except Exception as error:  # the copy is extra: the app boots without it
            logger.warning(f"rpg_traits: no copy on instantiate: {error}")
        try:
            # A setting made system level (the wiki's system_adopt, ed56c11+) takes its traits and sheets too.
            from zephyrex.extensions.rpg_traits.Adopt import register_adopt

            registry = ModelRegistry.attached()
            if registry is not None and not register_adopt(registry):
                logger.info("rpg_traits: the wiki offers no adopt hook; system_adopt leaves its traits and sheets as they are")
        except Exception as error:  # the adoption is extra: the app boots without it
            logger.warning(f"rpg_traits: no adopt hook: {error}")

    @classmethod
    @ability("check_requirements")
    @off_loop
    def check_requirements(cls, requester_id: str, campaign_id: str, hook_id: str) -> dict[str, Any]:
        """A plot hook's state for the campaign's party: resolved, available or blocked, with the
        character checks it fails (``unmet_checks``). A check gates whether the party may attempt the
        hook, never a roll's outcome. For the campaign's GM or one of its players."""
        manager: PersonTraitManager = cls.as_requester(PersonTraitManager, requester_id)
        return PartyChecks(manager.model_registry, requester_id).check(campaign_id, hook_id)

    @classmethod
    @ability("spells_for_campaign")
    @off_loop
    def spells_for_campaign(cls, requester_id: str, campaign_id: str) -> dict[str, Any]:
        """The spells of the campaign's game system, ``{"spells": [{"name", "slug", "description"}]}``
        (descriptions as stored), for the AI GM's "x casts y (its effects) on z" (the operator,
        2026-11-26). For the campaign's GM, its players, and anyone for a shared scenario."""
        from zephyrex.extensions.rpg_traits.Spells import spells_for_campaign

        manager: PersonTraitManager = cls.as_requester(PersonTraitManager, requester_id)
        return spells_for_campaign(manager.model_registry, requester_id, campaign_id)
