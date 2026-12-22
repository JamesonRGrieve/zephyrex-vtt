# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a fighter's nerve is tested, and why (the operator, 2026-12-16 and 2026-12-22): a side that
loses its leader or half its number, or is clearly beaten, makes a DC 10 Wisdom save, and one who
fails flees or surrenders. A fighter rolls once per cause in a fight: its result is kept on its
combatant (``morale``, JSON text). Pure: the caller reads the fight and rolls.

"Clearly beaten" is this module's reading: at half its hit points or fewer, with at least two foes
standing for each on its own side."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

DC = 10
ABILITY = "wisdom"


@dataclass(frozen=True)
class Record:
    """What a fighter's morale came to in this fight: the causes it held against, the one that broke
    it, and the side it was on then."""

    held: tuple[str, ...] = field(default_factory=tuple)
    broke: Optional[str] = None
    side: Optional[str] = None

    def text(self) -> str:
        return json.dumps({"held": list(self.held), "broke": self.broke, "side": self.side})

    @property
    def tested(self) -> tuple[str, ...]:
        return (*self.held, *((self.broke,) if self.broke else ()))


def record_of(raw: Any) -> Record:
    try:
        found = json.loads(raw or "{}")
        return Record(tuple(str(one) for one in found.get("held") or []), found.get("broke"), found.get("side"))
    except (AttributeError, TypeError, ValueError):
        return Record()


@dataclass(frozen=True)
class Nerve:
    """A fighter as morale sees it. ``standing``: not down, and not one whose nerve already broke."""

    person_id: str
    side: Optional[str]
    standing: bool
    hp: Optional[int] = None
    hp_max: Optional[int] = None


def fearless(block: Optional[Mapping[str, Any]]) -> bool:
    """Whether a fighter's stat block can't be frightened (an Animated Armor): its nerve is
    never tested. One with no stat block can be."""
    return "frightened" in ((block or {}).get("condition_immunities") or ())


def cause_for(one: Nerve, side: Sequence[Nerve], foes: Sequence[Nerve], leader_id: Optional[str], tested: Sequence[str]) -> Optional[str]:
    """The first cause this fighter hasn't been tested for, or None. ``side`` is everyone on its side,
    itself included, standing or not; ``foes`` is everyone it fights."""
    facing = sum(1 for foe in foes if foe.standing)
    if not one.standing or not facing:
        return None
    out = sum(1 for ally in side if not ally.standing)
    hurt = one.hp is not None and one.hp_max is not None and one.hp * 2 <= one.hp_max
    causes = {
        "leader_lost": any(ally.person_id == leader_id and not ally.standing for ally in side),
        "half_lost": out > 0 and out * 2 >= len(side),
        "beaten": hurt and facing >= 2 * (len(side) - out),
    }
    return next((name for name, met in causes.items() if met and name not in tested), None)
