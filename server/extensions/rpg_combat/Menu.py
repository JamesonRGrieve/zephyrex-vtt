# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a character can use outside a fight, for an actions bar (Zephyrex RPG, 2026-12-14, the
operator: "I used "healing touch" which doesn't exist. I think we need an actual spell and ability
menus in the actions bar."): each spell on their sheet with whether a slot lets them cast it now, their
slots left, their features, and the pack's tools. Pure: the caller reads the sheet and the slots."""

from collections.abc import Mapping, Sequence
from typing import Any, Optional

from zephyrex.extensions.rpg_combat.Spells import KnownSpell, _plain

# A target of these kinds is picked; anything else (self, an area, nothing stated) is not.
_PICKED = frozenset({"creature", "ally", "enemy", "object", "creatureOrObject"})
_SUMMARY = 200


def summary_of(data: Mapping[str, Any]) -> str:
    """A document's description as plain words, cut at a sentence end within 200 characters (or at a
    word, with an ellipsis, where the first sentence runs longer)."""
    text = _plain(str(((data.get("description") or {}).get("value")) or ""))
    if len(text) <= _SUMMARY:
        return text
    cut = text[:_SUMMARY]
    end = cut.rfind(". ")
    if end >= 40:
        return cut[: end + 1]
    return cut[: cut.rfind(" ")].rstrip(",;:") + "…"


def _activation(data: Mapping[str, Any]) -> Optional[str]:
    """The spell's casting time (action, bonus, reaction, minute…): its own, else its first activity's."""
    own = (data.get("activation") or {}).get("type")
    if own:
        return str(own)
    for activity in (data.get("activities") or {}).values():
        found = (activity.get("activation") or {}).get("type")
        if found:
            return str(found)
    return None


def _range_words(data: Mapping[str, Any]) -> Optional[str]:
    """Its range as the sheet says it: "120 ft", "touch", "self"; none where none is stated."""
    found = data.get("range") or {}
    units, value = found.get("units"), found.get("value")
    if value not in (None, ""):
        return f"{value} {units or 'ft'}"
    return str(units) if units else None


def _needs_target(data: Mapping[str, Any]) -> bool:
    """Whether casting it picks a target: a range other than self, and a creature or object it affects."""
    if (data.get("range") or {}).get("units") == "self":
        return False
    target = data.get("target") or {}
    kind = (target.get("affects") or {}).get("type") or target.get("type")
    return kind in _PICKED


def _resolves(data: Mapping[str, Any]) -> Optional[str]:
    """What the server can apply when it's cast (as combat does): "heal", "damage", or none (the GM narrates)."""
    activities = (data.get("activities") or {}).values()
    if any(one.get("type") == "heal" and one.get("healing") for one in activities):
        return "heal"
    if any(((one.get("damage") or {}).get("parts")) for one in activities) or any(one.get("type") in ("attack", "save", "damage") for one in activities):
        return "damage"
    return None


def spell_entries(spells: Sequence[KnownSpell], slots_left: Mapping[int, int]) -> list[dict[str, Any]]:
    """Every spell on the sheet, utility ones too, cantrips first then by level and name: castable now
    when it's a cantrip or a slot of its level or higher is left (slot_levels: those slots)."""
    left = sorted(int(at) for at, count in slots_left.items() if int(count) > 0)
    found = []
    for spell in spells:
        data = spell.data or {}
        level = int(data.get("level") or 0)
        slot_levels = [at for at in left if at >= level] if level else []
        found.append(
            {
                "slug": spell.slug,
                "name": spell.name,
                "level": level,
                "castable": level == 0 or bool(slot_levels),
                "slot_levels": slot_levels,
                "casting_time": _activation(data),
                "range": _range_words(data),
                "needs_target": _needs_target(data),
                "resolves": _resolves(data),
                "summary": summary_of(data),
            }
        )
    return sorted(found, key=lambda one: (one["level"], one["name"].casefold()))


def slot_table(reading: Mapping[str, Any]) -> tuple[dict[str, dict[str, int]], Optional[dict[str, int]]]:
    """The slots by level (max and left; Pact Magic's apart) from rpg_combat's slot reading."""
    spent = {int(at): int(count) for at, count in (reading.get("spent") or {}).items()}
    slots = {
        str(at): {"max": int(count), "left": max(0, int(count) - spent.get(int(at), 0))}
        for at, count in sorted((reading.get("slots") or {}).items(), key=lambda one: int(one[0]))
    }
    pact = reading.get("pact")
    return slots, None if not pact else {"level": int(pact["level"]), "max": int(pact["count"]), "left": int(pact["left"])}


def tool_entries(pack: Mapping[str, Any], held: set[str]) -> list[dict[str, Any]]:
    """The pack's tools a check can name (rpg_dice's test, by slug), each with its ability and whether
    the sheet holds it (rank 1+: the Proficiency Bonus applies)."""
    return [
        {"slug": one["slug"], "name": one["name"], "ability": one.get("ability"), "proficient": one["slug"] in held}
        for one in pack.get("tools") or []
    ]
