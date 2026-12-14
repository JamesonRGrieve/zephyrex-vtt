# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Prone and Grappled change in a fight, by the pack's own conditions.effects (the Rules
Glossary, parsed by tools/foundry-bridge/srd5e.py), never one edition's numbers:

- an attack roll's Advantage and Disadvantage: the attacker's own conditions, the target's, and the
  reasons a caller already has (beyond normal range, an enemy close by); both on one roll cancel
  when the pack says so (They Don't Stack);
- a mover's Speed: Grappled holds it at 0; Prone costs half of it to stand, and not at Speed 0
  (a Dash after standing is reckoned as twice what's left, which is never more than the rules allow).

Conditions are names in a character's lasting state (Recovery.set_condition). Who grapples whom is
the combatant row's grappled_by (rpg_combat 008)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

PRONE = "Prone"
GRAPPLED = "Grappled"


def effects_of(pack: Mapping[str, Any]) -> dict[str, Any]:
    return dict((pack.get("conditions") or {}).get("effects") or {})


@dataclass
class RollMode:
    """An attack roll's mode, and every reason on each side, said as a sentence."""

    mode: Optional[str] = None  # "advantage", "disadvantage" or None (one d20)
    advantage: list[str] = field(default_factory=list)
    disadvantage: list[str] = field(default_factory=list)

    @property
    def cancelled(self) -> bool:
        return self.mode is None and bool(self.advantage) and bool(self.disadvantage)

    def reason(self) -> Optional[str]:
        """The reasons for the mode the roll has, joined; None when it has neither."""
        if self.mode == "advantage":
            return "; ".join(self.advantage)
        if self.mode == "disadvantage":
            return "; ".join(self.disadvantage)
        return None

    def note(self, pack: Mapping[str, Any]) -> str:
        """The roll's mode as said after its hit_at: how many dice and which one is kept, or that
        Advantage and Disadvantage cancel."""
        rule = (pack.get("test") or {}).get("advantage") or {}
        die = int((pack.get("test") or {}).get("die", 20))
        if self.cancelled:
            return f"; Advantage ({'; '.join(self.advantage)}) and Disadvantage ({'; '.join(self.disadvantage)}) cancel: one d{die}"
        if self.mode is None:
            return ""
        label = "Advantage" if self.mode == "advantage" else "Disadvantage"
        kept = f": {int(rule['dice'])} d{die}, the {rule[self.mode]} kept" if rule.get("dice") and rule.get(self.mode) else ""
        return f"; rolled with {label} ({self.reason()}){kept}"


def attack_mode(
    pack: Mapping[str, Any],
    attacker: Collection[str],
    target: Collection[str],
    feet: Optional[int],
    grappler: Optional[str] = None,
    target_id: Optional[str] = None,
    disadvantage: Optional[str] = None,
    advantage: Optional[str] = None,
) -> RollMode:
    """An attack roll's mode against one target. ``attacker`` and ``target`` are their condition
    names, ``feet`` the distance the roll is made from (None: unknown, so a Prone target's
    distance rule isn't applied), ``grappler`` who holds the attacker (combatants.grappled_by; None:
    unknown, so the "other than the grappler" rule isn't applied), and ``disadvantage`` and
    ``advantage`` reasons the caller already has."""
    effects = effects_of(pack)
    made = RollMode()
    if disadvantage:
        made.disadvantage.append(disadvantage)
    if advantage:
        made.advantage.append(advantage)
    prone = effects.get(PRONE) or {}
    grappled = effects.get(GRAPPLED) or {}
    if PRONE in attacker and prone.get("own_attacks"):
        _side(made, prone["own_attacks"]).append("the attacker is Prone")
    if GRAPPLED in attacker and grappled.get("attacks_not_at_grappler") and grappler and target_id and grappler != target_id:
        _side(made, grappled["attacks_not_at_grappler"]).append("the attacker is Grappled, and the target isn't its grappler")
    if PRONE in target and prone.get("attacked_within_ft") is not None and feet is not None:
        within = feet <= int(prone["attacked_within_ft"])
        side = prone.get("attacked_within") if within else prone.get("attacked_beyond")
        if side:
            where = f"within {int(prone['attacked_within_ft'])} ft" if within else f"{feet} ft away"
            _side(made, side).append(f"the target is Prone, {where}")
    if made.advantage and made.disadvantage:
        # Both on one roll: neither, one d20 (the pack's test.advantage.both, They Don't Stack).
        made.mode = None
    elif made.advantage:
        made.mode = "advantage"
    elif made.disadvantage:
        made.mode = "disadvantage"
    return made


def _side(made: RollMode, side: str) -> list[str]:
    return made.advantage if side == "advantage" else made.disadvantage


@dataclass
class Footing:
    """A mover's Speed this turn, after its conditions: the feet left to move, whether it stands up
    first (Prone: half its Speed, rounded down), and why it can't move at all."""

    feet: int
    stands: bool = False
    held: Optional[str] = None


def footing(pack: Mapping[str, Any], conditions: Collection[str], speed_ft: int) -> Footing:
    """What a mover's conditions leave of its Speed (in feet): Grappled, Speed 0; Prone, half of it
    (rounded down) spent to stand, and no standing at Speed 0."""
    effects = effects_of(pack)
    grappled = effects.get(GRAPPLED) or {}
    prone = effects.get(PRONE) or {}
    if GRAPPLED in conditions and grappled.get("speed") is not None and int(grappled["speed"]) == 0:
        return Footing(0, held="it is Grappled (Speed 0)")
    if PRONE in conditions and prone.get("stand_up") == "half_speed":
        if speed_ft <= 0:
            return Footing(0, held="it is Prone at Speed 0 and can't stand")
        return Footing(speed_ft - speed_ft // 2, stands=True)
    return Footing(speed_ft)


def escape_of(pack: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The pack's escape from a grapple (Ending a Grapple): the skill checks and what else ends it."""
    return (((pack.get("unarmed_strike") or {}).get("options") or {}).get("grapple") or {}).get("escape")


def conditions_named(raw: Any) -> set[str]:
    """Condition names from a lasting state's conditions (a JSON list, a list, or nothing)."""
    import json

    if not raw:
        return set()
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return set()
    return {str(one) for one in raw or []}
