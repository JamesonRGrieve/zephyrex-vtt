# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generated loot at every location of a campaign (the operator, 2026-11-29: "every location should
have loot, both authored and generated"; the rule, "Homebrew table (Recommended)"). The SRD has no
treasure tables, so the pack's ``location_loot`` is labelled homebrew: its chances and coins are the
operator's house rule, and what is rolled on is the SRD's own (the Trinkets table, the trade goods a
hand can carry, a magic item of the rarity Random Magic Item Rarity by Level gives).

Each location is rolled once a playthrough (LocationLootModel), and what it rolls lies there as the
wiki's item instances (a place, nobody carrying them). Authored loot is never touched. A trinket is
made the campaign's own item (no canon item holds it); a trade good or magic item is the canon item
of that name, and one the wiki lacks is reported, not invented; coins lie as a stack of the
currency's item."""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from fastapi import HTTPException
from zephyrex.extensions.rpg_dice.Dice import roll
from zephyrex.extensions.rpg_dice.Items import item_named
from zephyrex.lib.Environment import env

Draw = Callable[[int], int]
# Locations that are a person's (where an item is worn or wielded) have no loot lying in them.
WORN_KINDS = frozenset({"equipment_slot", "body_part"})
COIN_NAMES = {"cp": "Copper Piece", "sp": "Silver Piece", "ep": "Electrum Piece", "gp": "Gold Piece", "pp": "Platinum Piece"}
SRD_521 = "D&D 5e SRD 5.2.1 (CC-BY-4.0)"


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message})


def _live(manager: Any, **filters: Any) -> list[Any]:
    return list(manager.list(filters=[manager.DB.deleted_at.is_(None)], **filters))


def _chance(draw: Draw, chance: float) -> bool:
    """A d100 against a chance (0..1): 1 always, 0 never."""
    return draw(100) <= round(float(chance) * 100)


def _on(table: list[dict[str, Any]], face: int) -> Optional[dict[str, Any]]:
    return next((one for one in table if one["range"][0] <= face <= one["range"][1]), None)


class LocationLoot:
    """A campaign's generated loot, for a requester already known to be its GM."""

    def __init__(self, model_registry: Any, requester_id: str, campaign: Any, pack: dict[str, Any], draw: Draw) -> None:
        self.model_registry = model_registry
        self.requester_id = str(requester_id)
        self.campaign = campaign
        self.table = pack.get("location_loot") or {}
        if not self.table:
            raise _refuse(f"{pack.get('system') or 'This system'}'s rules pack has no location loot table")
        self.draw = draw
        self.level = max(1, int(getattr(campaign, "starting_level", None) or 1))

    def _manager(self, name: str, requester: Optional[str] = None) -> Any:
        from zephyrex.extensions.world_inventory import BLL_WorldInventory  # type: ignore[import-not-found]

        return getattr(BLL_WorldInventory, name)(requester_id=requester or self.requester_id, model_registry=self.model_registry)

    def roll_one(self) -> dict[str, Any]:
        """One location's roll, nothing written: {items: [{name, quantity, kind, canon}], coins, gaps}."""
        rule = self.table["rule"]
        items: list[dict[str, Any]] = []
        gaps: list[str] = []
        if _chance(self.draw, rule.get("trinket_chance", 0)):
            entry = _on(self.table["trinkets"]["table"], self.draw(100))
            if entry is not None:
                items.append({"name": entry["text"], "quantity": 1, "kind": "trinket", "canon": False})
        goods = self.table["trade_goods"]["goods"]
        if goods and _chance(self.draw, rule.get("trade_goods_chance", 0)):
            items.append({"name": goods[self.draw(len(goods)) - 1]["name"], "quantity": 1, "kind": "trade good", "canon": True})
        magic = self.table["magic_items"]
        if _chance(self.draw, rule.get("magic_item_chance", 0)):
            band = next((one for one in magic["rarity_by_level"] if one["levels"][0] <= self.level <= one["levels"][1]), magic["rarity_by_level"][-1])
            found = _on(band["results"], self.draw(100))
            names = magic["by_rarity"].get(found["rarity"]) if found else None
            if names:
                items.append({"name": names[self.draw(len(names)) - 1], "quantity": 1, "kind": f"{found['rarity']} magic item", "canon": True})
            else:
                gaps.append(f"no SRD magic item of rarity {found['rarity'] if found else '?'}")
        coins = rule.get("coins") or {}
        amount = int(roll(str(coins["formula"]), self.draw, {"level": float(self.level)}).total) if coins.get("formula") else 0
        return {"items": items, "coins": {str(coins.get("currency") or "gp"): amount} if amount > 0 else {}, "gaps": gaps}

    def _campaign_item(self, name: str, kind: str, source: Optional[str], stack: int) -> Any:
        """The campaign's own item of that name (a trinket, a coin), made once."""
        items = self._manager("ItemManager")
        mine = [one for one in items.list(name=name) if str(getattr(one, "campaign_id", "") or "") == str(self.campaign.id) and not getattr(one, "deleted_at", None)]
        if mine:
            return mine[0]
        fields: dict[str, Any] = {"name": name, "kind": kind, "campaign_id": str(self.campaign.id), "stack_size": stack}
        fields.update({"provenance": "official", "source": source} if source else {"provenance": "homebrew"})
        return items.create(**fields)

    def place(self, location: Any, rolled: dict[str, Any]) -> dict[str, Any]:
        """What was rolled, lying at the location as the wiki's item instances."""
        instances = self._manager("ItemInstanceManager")
        placed: list[dict[str, Any]] = []
        for one in rolled["items"]:
            item = self._campaign_item(one["name"], "misc", SRD_521, 1) if not one["canon"] else item_named(self.model_registry, self.campaign, (one["name"],), "5.2.1")
            if item is None:
                rolled["gaps"].append(f"No item called {one['name']!r} in the wiki: not placed")
                continue
            made = instances.create(item_id=str(item.id), location_id=str(location.id), quantity=int(one["quantity"]))
            placed.append({**one, "item_id": str(item.id), "item_instance_id": str(made.id)})
        for currency, amount in rolled["coins"].items():
            name = COIN_NAMES.get(currency, currency)
            coin = item_named(self.model_registry, self.campaign, (name, f"{name}s")) or self._campaign_item(name, "currency", None, 100000)
            made = instances.create(item_id=str(coin.id), location_id=str(location.id), quantity=int(amount))
            placed.append({"name": coin.name, "quantity": int(amount), "kind": "coins", "item_id": str(coin.id), "item_instance_id": str(made.id)})
        return {**rolled, "items": placed}

    def roll_all(self, dry_run: bool) -> dict[str, Any]:
        from zephyrex.extensions.rpg_dice.BLL_RPGDice import LocationLootManager  # type: ignore[import-not-found]
        from zephyrex.extensions.world_spatial.BLL_WorldSpatial import LocationManager  # type: ignore[import-not-found]

        records = LocationLootManager(requester_id=str(env("ROOT_ID")), model_registry=self.model_registry)
        done = {str(one.location_id) for one in _live(records, campaign_id=str(self.campaign.id))}
        places = _live(LocationManager(requester_id=str(env("ROOT_ID")), model_registry=self.model_registry), campaign_id=str(self.campaign.id))
        rolled: list[dict[str, Any]] = []
        already = 0
        for location in sorted(places, key=lambda one: (str(one.name or ""), str(one.id))):
            if getattr(location, "kind", None) in WORN_KINDS:
                continue
            if str(location.id) in done:
                already += 1
                continue
            result = self.roll_one()
            if not dry_run:
                result = self.place(location, result)
                records.create(campaign_id=str(self.campaign.id), location_id=str(location.id), result=json.dumps(result, ensure_ascii=False))
            rolled.append({"location_id": str(location.id), "name": location.name, **result})
        return {
            "campaign_id": str(self.campaign.id),
            "level": self.level,
            "dry_run": dry_run,
            "homebrew": self.table.get("label"),
            "rolled": rolled,
            "already_rolled": already,
        }
