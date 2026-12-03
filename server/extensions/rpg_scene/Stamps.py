# SPDX-License-Identifier: AGPL-3.0-or-later
"""A map's stamps as live scene objects (the operator, 2026-12-03: "We need depth so that stamps can
mutate based on game state changes"; never flattened into the map's picture). Pure helpers:

- where a stamp's art is loaded from: a pack id and a path under the pack's root, resolved through
  VTT_STAMP_PACKS (JSON {pack id: base URL}) over the default, the cartography gallery's published
  copy (the operator, 2026-12-03: "reference the Github hosted ones for now");
- which stamps are surfaces things lie on (a table, a counter, a desk);
- which lying items belong on a surface (tableware), and where on the surfaces they go;
- the stamp art an item is drawn with by default, until its content names its own.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from typing import Optional
from urllib.parse import quote

# The gallery's previews of the open pack: every published stamp at its pack path (Cartography
# Assets, 2026-12-03: full size, lossy WebP, `access-control-allow-origin: *`).
DEFAULT_PACKS = {
    "zephyr-cartography-assets": "https://jamesonrgrieve.github.io/zephyr-cartography-assets/previews/zephyr-cartography-assets/",
}
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-/]*$")
_SURFACE = re.compile(r"\b(table|counter|desk|nightstand|workbench|altar|bar)\b", re.IGNORECASE)
_NOT_SURFACE = re.compile(r"\b(stool|bench|shelf|chair|rack|post|tabletop)\b", re.IGNORECASE)
# Things set out on a table, by a word of the item's name.
_TABLEWARE = re.compile(
    r"\b(tankards?|mugs?|cups?|goblets?|glass(es)?|plates?|bowls?|dish(es)?|forks?|spoons?|knife|knives|cutlery|"
    r"jugs?|pitchers?|bottles?|flasks?|candles?|candlesticks?|dice|cards?|coins?|gold pieces?|silver pieces?|copper pieces?|gold|ladle)\b",
    re.IGNORECASE,
)
# Art an item is drawn with when its content names none: the open pack's plan-view stamps (paths
# checked against the published gallery, 2026-12-03). Cutlery, a bare plate and coins have no
# plan-view stamp yet (Cartography Assets I331); they draw as the map's own marker meanwhile.
DEFAULT_ITEM_STAMPS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(tankards?|mugs?)\b", re.IGNORECASE), "ai/stamps/interior/drinkware_tankards_01.webp"),
    (re.compile(r"\b(cups?|goblets?|glass(es)?)\b", re.IGNORECASE), "ai/stamps/interior/drinkware_glasses_02.webp"),
    (re.compile(r"\b(candles?|candlesticks?)\b", re.IGNORECASE), "ai/stamps/interior/candle_bank_small_brass_candle_01.webp"),
    (re.compile(r"\bdice\b", re.IGNORECASE), "ai/stamps/interior/tabletop_card_game_dice_coins_02.webp"),
    (re.compile(r"\bcards?\b", re.IGNORECASE), "ai/stamps/interior/tabletop_card_game_cards_coins_01.webp"),
    (re.compile(r"\bbrooms?\b", re.IGNORECASE), "ai/stamps/interior/broom_broom_01.webp"),
]
DEFAULT_PACK = "zephyr-cartography-assets"
# How many of a stack are set out (one per table, round the room); the rest are counted, not drawn.
MOST_SET_OUT = 6


def packs() -> dict[str, str]:
    """Each pack id's base URL: VTT_STAMP_PACKS over the default."""
    found = dict(DEFAULT_PACKS)
    raw = os.environ.get("VTT_STAMP_PACKS", "").strip()
    if raw:
        try:
            given = json.loads(raw)
        except ValueError:
            given = {}
        if isinstance(given, dict):
            found.update({str(key): str(value) for key, value in given.items() if value})
    return found


def safe_path(path: str) -> bool:
    """A path under a pack's root: no scheme, no climbing out, no leading slash."""
    return bool(_SAFE_PATH.match(path)) and ".." not in path.split("/") and "//" not in path


def stamp_url(pack: Optional[str], path: Optional[str]) -> Optional[str]:
    """Where a stamp's art is loaded from; none for an unknown pack or a path that isn't one."""
    if not pack or not path or not safe_path(path):
        return None
    base = packs().get(pack)
    if not base:
        return None
    return base.rstrip("/") + "/" + quote(path)


def is_surface(name: Optional[str]) -> bool:
    """Whether things are set on a stamp of this name: a table, a counter, a desk (not a stool or a
    shelf, nor the "tabletop" clutter already on one)."""
    return bool(name) and bool(_SURFACE.search(name or "")) and not _NOT_SURFACE.search(name or "")


def tableware(name: Optional[str]) -> bool:
    """Whether a lying item of this name is set out on a table rather than piled on the floor."""
    return bool(name) and bool(_TABLEWARE.search(name or ""))


def item_stamp(name: Optional[str]) -> Optional[str]:
    """The default stamp an item of this name is drawn with, its URL; none where there's no art."""
    for pattern, path in DEFAULT_ITEM_STAMPS:
        if name and pattern.search(name):
            return stamp_url(DEFAULT_PACK, path)
    return None


# Where on a surface things go, as fractions of its box: corners in, then the middle and the sides.
_SLOTS = [(0.3, 0.3), (0.7, 0.7), (0.7, 0.3), (0.3, 0.7), (0.5, 0.5), (0.5, 0.25), (0.5, 0.75), (0.25, 0.5), (0.75, 0.5)]


def set_out(surfaces: Sequence[tuple[float, float, float, float]], stacks: Sequence[int]) -> list[list[tuple[float, float]]]:
    """Places on the surfaces (left, top, width, height) for each stack (its quantity), in order:
    a stack goes round the tables, one per table and at most MOST_SET_OUT, each on a slot of that
    table no earlier stack took; a table's slots used up, the next free one. Centres, scene pixels.
    With no surfaces, nothing is set out (the caller piles them)."""
    if not surfaces:
        return [[] for _ in stacks]
    used = [0] * len(surfaces)
    start = 0
    out: list[list[tuple[float, float]]] = []
    capacity = len(_SLOTS)
    for quantity in stacks:
        places: list[tuple[float, float]] = []
        want = max(1, min(quantity, MOST_SET_OUT, len(surfaces)))
        tried = 0
        index = start
        while len(places) < want and tried < len(surfaces):
            if used[index] < capacity:
                left, top, width, height = surfaces[index]
                fx, fy = _SLOTS[used[index]]
                places.append((left + fx * width, top + fy * height))
                used[index] += 1
            index = (index + 1) % len(surfaces)
            tried += 1
        start = (start + 1) % len(surfaces)
        out.append(places)
    return out
