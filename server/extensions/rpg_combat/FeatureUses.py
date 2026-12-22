# SPDX-License-Identifier: AGPL-3.0-or-later
"""How often a feature can be used and what a rest gives back, read from its own module document's
``uses`` (the operator, 2026-12-22: features_spent, refilled by rests per recharge). The documents
state the most in a few forms, all read here: a number, a class table's value (``@scale.fighter.second-wind``),
the Proficiency Bonus, an ability modifier of at least 1, or a multiple of a class's level. Any other
form is no limit this knows (None), never a guess. Pure: the caller reads the sheet and the documents."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Optional

# dnd5e writes 20 as the "uses" of a feature it only counts (Relentless Rage's and Overchannel's rising
# cost): not a limit a player has.
_COUNTER = "20"
ABILITIES = {"str": "strength", "dex": "dexterity", "con": "constitution", "int": "intelligence", "wis": "wisdom", "cha": "charisma"}


@dataclass(frozen=True)
class Sheet:
    """What a use limit may name: ability scores, the Proficiency Bonus, and each class the character
    has by its document's identifier: its level (None when it isn't known) and its document."""

    scores: Mapping[str, float]
    proficiency: int
    classes: Mapping[str, tuple[Optional[int], Mapping[str, Any]]]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold().replace("'", "")).strip("-")


def scale_value(document: Mapping[str, Any], key: str, level: int) -> Optional[int]:
    """A class table's number at a level: the ScaleValue named ``key`` (its identifier, else its title)."""
    from zephyrex.extensions.rpg_builder.Pregen import advancements_of  # type: ignore[import-not-found]

    for one in advancements_of(document):
        found = one.get("configuration") or {}
        if one.get("type") != "ScaleValue" or found.get("type") != "number":
            continue
        if (found.get("identifier") or _slug(str(one.get("title") or ""))) != key:
            continue
        reached = [int(at) for at in found.get("scale") or {} if int(at) <= level]
        return int(found["scale"][str(max(reached))]["value"]) if reached else None
    return None


def most(formula: Any, sheet: Sheet) -> Optional[int]:
    """The most uses ``formula`` gives this character, or None for no limit, or one this can't read."""
    text = re.sub(r"\s+", "", str(formula if formula is not None else ""))
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1]
    if text == _COUNTER:
        return None
    if text.isdigit():
        return int(text) or None
    if text == "@prof":
        return sheet.proficiency or None
    if match := re.fullmatch(r"max\(1,@abilities\.(\w{3})\.mod\)", text):
        score = sheet.scores.get(ABILITIES.get(match.group(1), ""))
        return None if score is None else max(1, (int(score) - 10) // 2)
    if match := re.fullmatch(r"@scale\.([\w-]+)\.([\w-]+)", text):
        level, document = sheet.classes.get(match.group(1), (None, {}))
        return None if level is None else scale_value(document, match.group(2), level)
    if match := re.fullmatch(r"(\d+)\*@classes\.([\w-]+)\.levels", text):
        level, _ = sheet.classes.get(match.group(2), (None, {}))
        return None if level is None else int(match.group(1)) * level
    return None


def recovers(document: Mapping[str, Any]) -> dict[str, Any]:
    """What each rest gives back: "all", or a number. A Long Rest gives what a Short Rest does too."""
    found: dict[str, Any] = {}
    for one in (document.get("uses") or {}).get("recovery") or []:
        kind = {"sr": "short", "lr": "long"}.get(str(one.get("period")))
        if kind is None:
            continue
        if one.get("type") == "recoverAll":
            found[kind] = "all"
        elif one.get("type") == "formula" and str(one.get("formula") or "").strip().isdigit():
            found[kind] = int(str(one["formula"]).strip())
    if "short" in found:
        found.setdefault("long", found["short"])
    return found


def spent_of(raw: Any) -> dict[str, int]:
    """Uses spent by feature slug, from the stored JSON text."""
    try:
        found = json.loads(raw or "{}")
        return {str(slug): int(count) for slug, count in found.items() if int(count) > 0}
    except (AttributeError, TypeError, ValueError):
        return {}


def uses_of(document: Mapping[str, Any], sheet: Sheet, spent: int) -> Optional[dict[str, Any]]:
    """A feature's uses for this character ({max, left, recovers}), or None when it has no limit."""
    limit = most((document.get("uses") or {}).get("max"), sheet)
    return None if limit is None else {"max": limit, "left": max(0, limit - spent), "recovers": recovers(document)}


def after_rest(spent: Mapping[str, int], features: Mapping[str, Mapping[str, Any]], kind: str) -> dict[str, int]:
    """Uses still spent after a rest of ``kind``; one the sheet no longer limits is forgotten."""
    left: dict[str, int] = {}
    for slug, count in spent.items():
        if slug not in features:
            continue
        back = features[slug]["recovers"].get(kind, 0)
        remaining = 0 if back == "all" else count - int(back)
        if remaining > 0:
            left[slug] = remaining
    return left


def limited(documents: Sequence[tuple[str, Mapping[str, Any]]], sheet: Sheet, spent: Mapping[str, int]) -> dict[str, dict[str, Any]]:
    """Every feature with a limit, by slug, as uses_of() has it."""
    found = {slug: uses_of(document, sheet, spent.get(slug, 0)) for slug, document in documents}
    return {slug: one for slug, one in found.items() if one is not None}
