# SPDX-License-Identifier: AGPL-3.0-or-later
"""Starting equipment as the player chooses it (Zephyrex RPG, 2026-12-09: a described sellsword who
"carries a longsword" came out with the Barbarian's greataxe and no longsword). The SRD 5.2.1 gives
each class and background a kit or its gold instead (Creating a Character › Step 5; the Fighter two
kits or gold): the pack's ``starting_equipment`` lists each one's ``options``, labelled A, B, C. Gold
buys from the equipment chapter: here the weapons and armor the class is proficient with, at the
pack's prices (Equipment › Weapons; Armor), one at a time while the gold lasts.

Pure: the pack and the choices are passed in. Nothing is stored: the caller passes its picks to
builder_choices (to see what is left to buy) and to finish_build (to give them).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Optional

# Copper pieces in each coin (Equipment › Coins).
CP = {"cp": 1, "sp": 10, "ep": 50, "gp": 100, "pp": 1000}
# The choice kinds this module lists, and the buy step's "stop buying".
KIT_KINDS = {"class": "kit:class", "background": "kit:background"}
BUY_KIND = "buy"
DONE = "done"


class KitError(ValueError):
    """A kit or a purchase the rules don't allow: an option the kit hasn't, gold that doesn't reach."""


def to_cp(coins: Mapping[str, int]) -> int:
    return sum(int(count) * CP.get(str(currency).lower(), 0) for currency, count in coins.items())


def from_cp(total: int) -> dict[str, int]:
    """Copper as the fewest gold, silver and copper pieces (the coins starting gold is counted in)."""
    coins = {"gp": total // 100, "sp": total % 100 // 10, "cp": total % 10}
    return {currency: count for currency, count in coins.items() if count}


def coins_text(coins: Mapping[str, int]) -> str:
    return ", ".join(f"{count} {currency.upper()}" for currency, count in coins.items() if count) or "nothing"


def price_cp(entry: Mapping[str, Any]) -> Optional[int]:
    price = entry.get("price") or {}
    if not price.get("value"):
        return None
    return int(round(float(price["value"]) * CP.get(str(price.get("denomination") or "gp"), 100)))


def kit_of(pack: Mapping[str, Any], kind: str, name: str) -> Optional[Mapping[str, Any]]:
    """A class's or background's starting equipment in the pack, or None."""
    return ((pack.get("starting_equipment") or {}).get("classes" if kind == "class" else "backgrounds") or {}).get(name)


def options_of(kit: Optional[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return list((kit or {}).get("options") or [])


def option_named(kit: Optional[Mapping[str, Any]], label: str, owner: str) -> Mapping[str, Any]:
    found = next((one for one in options_of(kit) if one.get("label") == label), None)
    if found is None:
        labels = ", ".join(str(one.get("label")) for one in options_of(kit)) or "none"
        raise KitError(f"{owner}'s starting equipment has no option {label!r} (it has {labels})")
    return found


def option_text(option: Mapping[str, Any]) -> str:
    """"Option A: Greataxe, Handaxe ×4, Explorer's Pack, 15 GP"; "Option B: 75 GP"."""
    parts = [f"{one['name']} ×{one['count']}" if int(one.get("count") or 1) > 1 else str(one["name"]) for one in option.get("items") or []]
    parts += [f"{count} {currency.upper()}" for currency, count in (option.get("coins") or {}).items() if count]
    parts += [f"choose {one}" for one in option.get("choices") or []]
    return f"Option {option.get('label')}: {', '.join(parts) or 'nothing'}"


def _proficient(keys: Sequence[str], category: str, base_item: Optional[str]) -> bool:
    return category in keys or (base_item is not None and f"{category}:{base_item}" in keys)


def shop(pack: Mapping[str, Any], class_name: str) -> list[tuple[str, int]]:
    """What starting gold buys for a class: the pack's weapons and armor it is proficient with, by
    name with their price in copper, cheapest first."""
    keys = list((kit_of(pack, "class", class_name) or {}).get("proficient") or [])
    found: dict[str, int] = {}
    for weapon in pack.get("weapons") or []:
        cost = price_cp(weapon)
        if cost is not None and _proficient(keys, str(weapon.get("category")), weapon.get("base_item")):
            found[str(weapon["name"])] = cost
    for armour in pack.get("armor") or []:
        cost = price_cp(armour)
        if cost is not None and str(armour.get("category")) in keys:
            found[str(armour["name"])] = cost
    return sorted(found.items(), key=lambda one: (one[1], one[0].casefold()))


def buy(pack: Mapping[str, Any], class_name: str, coins: Mapping[str, int], names: Sequence[str]) -> tuple[list[tuple[str, int]], dict[str, int]]:
    """Buy ``names`` in turn with ``coins``: the items (by name, with a count) and the coins left. A
    name the class can't buy here, or one the gold no longer reaches, is refused."""
    prices = {name.casefold(): (name, cost) for name, cost in shop(pack, class_name)}
    left = to_cp(coins)
    bought: dict[str, tuple[str, int]] = {}
    for asked in names:
        found = prices.get(str(asked).strip().casefold())
        if found is None:
            raise KitError(f"{asked!r} isn't a weapon or armor a {class_name} can buy with starting gold")
        name, cost = found
        if cost > left:
            raise KitError(f"{name} costs {coins_text(from_cp(cost))}; only {coins_text(from_cp(left))} is left")
        left -= cost
        held = bought.get(name.casefold())
        bought[name.casefold()] = (name, (held[1] if held else 0) + 1)
    return list(bought.values()), from_cp(left)


def has_gold(pack: Mapping[str, Any], kits: Mapping[str, str], names: Mapping[str, str]) -> bool:
    """Whether a chosen kit is gold instead: only then is there anything to buy."""
    return any(
        option_named(kit_of(pack, kind, names[kind]), label, names[kind]).get("gold")
        for kind, label in kits.items()
        if names.get(kind)
    )
