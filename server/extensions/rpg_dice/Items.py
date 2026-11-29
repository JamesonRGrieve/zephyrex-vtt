# SPDX-License-Identifier: AGPL-3.0-or-later
"""A wiki Item found by name for a campaign: what the builder's starting kit (rpg_builder) and the
generated location loot (Loot.py) give. The wiki's compendium_import keeps the dnd5e packs' own names,
both SRD editions side by side, so a name is matched exactly (any case): the campaign's own item,
else its setting's canon, else its game system's shared one; between two editions, the one whose
source names the edition wanted."""

from __future__ import annotations

from typing import Any, Optional

from zephyrex.lib.Environment import env


def item_named(model_registry: Any, campaign: Any, names: tuple[str, ...], edition: Optional[str] = None) -> Any | None:
    """The wiki Item of one of ``names`` for ``campaign``, or None."""
    try:
        from zephyrex.extensions.world_inventory.BLL_WorldInventory import ItemManager  # type: ignore[import-not-found]
    except ImportError:
        return None
    items = ItemManager(requester_id=str(env("SYSTEM_ID")), model_registry=model_registry)
    wanted = {one.casefold() for one in names}
    found = [one for name in names for one in items.list(name=name)]
    found = [one for one in found if str(one.name or "").casefold() in wanted]
    if edition:
        found.sort(key=lambda one: f"SRD {edition}" not in str(getattr(one, "source", "") or ""))
    setting = getattr(campaign, "setting_id", None) if campaign is not None else None
    system = getattr(campaign, "game_system_id", None) if campaign is not None else None
    for keep in (
        lambda one: campaign is not None and str(getattr(one, "campaign_id", "") or "") == str(campaign.id),
        lambda one: setting is not None and not getattr(one, "campaign_id", None) and str(getattr(one, "setting_id", "") or "") == str(setting),
        lambda one: system is not None and not getattr(one, "campaign_id", None) and str(getattr(one, "game_system_id", "") or "") == str(system),
    ):
        match = next((one for one in found if keep(one)), None)
        if match is not None:
            return match
    return None
