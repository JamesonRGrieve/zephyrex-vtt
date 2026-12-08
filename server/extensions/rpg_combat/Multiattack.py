"""A stat block's Multiattack, read from its own text (the srd-5e pack's npcs.blocks[].multiattack, as
tools/foundry-bridge/srd5e.py resolves it from the 2024 actor pack): the attacks it makes in one action.

Only the text's first way is read ("…, or it makes three Slam attacks if it used Hasten" is passed
over), and what it "uses" besides attacking (a Tentacle's Consume Memories, a Spellcasting) is named
but not resolved here. Text that reads no other way is never guessed: it has no plan."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_COUNT = "(" + "|".join(COUNTS) + r"|\d+)"


@dataclass(frozen=True)
class Strikes:
    """``count`` attacks, each with any one of ``of`` (the block's attack names, as its text lists them)."""

    count: int
    of: tuple[str, ...]


@dataclass(frozen=True)
class Plan:
    strikes: tuple[Strikes, ...]
    also: tuple[str, ...] = field(default_factory=tuple)

    @property
    def total(self) -> int:
        return sum(one.count for one in self.strikes)


def _count(word: str) -> int:
    return int(word) if word.isdigit() else COUNTS[word]


def _base(name: str) -> str:
    """An attack's name without its form note ("Rend (Bear or Hybrid Form Only)" is the Rend)."""
    return re.sub(r"\s*\([^)]*\)\s*$", "", name).strip().casefold()


def _names(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in re.split(r",? (?:or|and) |, ", text.strip()) if part.strip())


def plan_of(text: Optional[str], name: str) -> Optional[Plan]:
    """The attacks ``name``'s Multiattack ``text`` makes, or None when it says nothing this reads."""
    if not text:
        return None
    first = text.split(". ")[0].rstrip(".")
    lead = f"the {name.lower()} "
    if not first.lower().startswith(lead):
        return None
    body = first[len(lead):]
    body = body[len("makes "):] if body.startswith("makes ") else body
    # Its first way only.
    body = re.split(r",? or (?:it )?(?:makes|uses) | or uses ", body)[0]
    strikes: list[Strikes] = []
    also: list[str] = []
    clauses = re.split(rf",? and (?:it )?(?=(?:{'|'.join(COUNTS)}|\d+|uses|makes|can)\b)|, (?=(?:{'|'.join(COUNTS)}|\d+|uses|makes)\b)", body)
    for clause in clauses:
        clause = clause.strip()
        clause = clause[len("makes "):] if clause.startswith("makes ") else clause
        if match := re.fullmatch(rf"{_COUNT} (?:other )?attacks?,? using (.+?) in any combination", clause):
            strikes.append(Strikes(_count(match.group(1)), _names(match.group(2))))
        elif match := re.fullmatch(rf"{_COUNT} (.+?) attacks?", clause):
            strikes.append(Strikes(_count(match.group(1)), _names(match.group(2))))
        elif match := re.fullmatch(r"(?:can )?uses? (?:either )?(.+?)(?: twice| if available)?", clause):
            also.extend(_names(match.group(1)))
        elif match := re.fullmatch(rf"{_COUNT} ([A-Z][^,]*)", clause):
            # "makes three Rend": the attack named without the word.
            strikes.append(Strikes(_count(match.group(1)), _names(match.group(2))))
        else:
            return None
    if not strikes or any(not one.of for one in strikes):
        return None
    return Plan(tuple(strikes), tuple(also))


def sequence(plan: Plan, held: list[str]) -> Optional[list[str]]:
    """The attacks, in order, a creature holding the attacks ``held`` (by name) makes: each group with
    the first of its attacks it holds. None when a group names none it holds (it can't make them)."""
    by_name = {one.casefold(): one for one in held}
    for one in held:
        by_name.setdefault(_base(one), one)
    made: list[str] = []
    for group in plan.strikes:
        pick = next((by_name[one.casefold()] for one in group.of if one.casefold() in by_name), None)
        if pick is None:
            return None
        made.extend([pick] * group.count)
    return made


def summary(plan: Plan, made: list[str]) -> str:
    """"2 Tentacle attacks", "1 Bite and 1 Claw attack": the attacks it makes, by name, in order."""
    counted: dict[str, int] = {}
    for one in made:
        counted[one] = counted.get(one, 0) + 1
    words = [f"{count} {name}" for name, count in counted.items()]
    text = (" and ".join(words) if len(words) < 3 else ", ".join(words[:-1]) + ", and " + words[-1]) + (" attack" if plan.total == 1 else " attacks")
    return text + (f"; also uses {', '.join(plan.also)} (not resolved here)" if plan.also else "")
