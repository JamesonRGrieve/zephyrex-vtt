# SPDX-License-Identifier: AGPL-3.0-or-later
"""Picking a compendium stat block for an NPC from their role and a line about them (rpg_builder's
npc_sheet). Pure. The blocks and their numbers are the pack's (srd-5e: the SRD's creatures, every type); this
only chooses one, by the words of the role and hint against each block's name, and a few common
roles the SRD names differently (a barkeeper is a Commoner, a watchman a Guard). A creature that
isn't a humanoid is chosen only when the role itself names it, never from the hint. With no match,
the pack's generic block (the Commoner), marked as the template.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

# Common roles → the SRD block that plays them (vtt's matching, not rules data).
ROLE_WORDS: dict[str, str] = {
    "barkeep": "commoner", "barkeeper": "commoner", "bartender": "commoner", "innkeeper": "commoner",
    "tavern": "commoner", "keeper": "commoner", "merchant": "commoner", "shopkeeper": "commoner",
    "farmer": "commoner", "villager": "commoner", "peasant": "commoner", "servant": "commoner",
    "watchman": "guard", "watch": "guard", "soldier": "guard", "sentry": "guard", "guardsman": "guard",
    "brigand": "bandit", "thief": "bandit", "outlaw": "bandit", "highwayman": "bandit", "robber": "bandit",
    "thug": "tough", "bruiser": "tough", "enforcer": "tough", "bouncer": "tough", "brawler": "tough", "heavy": "tough",
    "lord": "noble", "lady": "noble", "aristocrat": "noble", "courtier": "noble", "duke": "noble",
    "cleric": "priest", "acolyte": "priest-acolyte", "monk": "priest-acolyte", "templar": "knight",
    "mercenary": "warrior-veteran", "veteran": "warrior-veteran", "sellsword": "warrior-veteran",
    "infantry": "warrior-infantry", "militia": "warrior-infantry", "wizard": "mage", "sorcerer": "mage",
    "hunter": "scout", "ranger": "scout", "tracker": "scout", "agent": "spy", "informant": "spy",
    "cult": "cultist", "cultist": "cultist", "fanatic": "cultist-fanatic", "killer": "assassin", "sailor": "pirate",
}

# Words that say nothing about who someone is; the linking ones also end the role's main phrase
# ("captain of the watch" is a captain).
LINKS = frozenset({"of", "in", "at", "on", "from", "with", "for", "to", "by", "who"})
SMALL_WORDS = LINKS | {"a", "an", "the", "and", "or", "his", "her", "their", "its", "s", "o"}


def words(text: str) -> list[str]:
    """The text's words, without the small ones. A hyphenated word is one word: a half-orc is no half-dragon."""
    return [word for word in re.findall(r"[a-z]+(?:-[a-z]+)*", text.lower()) if word not in SMALL_WORDS]


def main_phrase(role: str) -> list[str]:
    """The role's words up to its first linking word; its last word is what the person is."""
    kept: list[str] = []
    for word in re.findall(r"[a-z]+(?:-[a-z]+)*", role.lower()):
        if word in LINKS and kept:
            break
        if word not in SMALL_WORDS:
            kept.append(word)
    return kept


def pick(blocks: Sequence[Mapping[str, Any]], generic: str, role: str, hint: str = "") -> tuple[Mapping[str, Any], Literal["compendium", "template"]]:
    """The block the role names; else the humanoid its words (then the hint's) fit best; else another
    creature whose name has the role's main word ("goblin"); else the generic block."""
    names = {block["slug"]: words(block["name"]) for block in blocks}
    role_words, hint_words, phrase = words(role), words(hint), main_phrase(role)

    def simplest(block: Mapping[str, Any]) -> tuple[int, float]:  # between equals: the plainer name, then the lower CR
        return -len(names[block["slug"]]), -float(block.get("cr") or 0)

    named = [block for block in blocks if (name := names[block["slug"]]) and (name == role_words or name == phrase[-len(name):])]
    if named:
        return max(named, key=lambda block: len(names[block["slug"]])), "compendium"

    def score(block: Mapping[str, Any]) -> int:
        name, total = names[block["slug"]], 0
        for weight, said in ((3, role_words), (1, hint_words)):
            for word in said:
                if word in name or word == block["slug"]:
                    total += weight * 2
                total += weight * sum(part in name for part in ROLE_WORDS.get(word, "").split("-"))
        return total

    humanoids = [(score(block), block) for block in blocks if block.get("type", "humanoid") == "humanoid"]
    fitting = [(points, block) for points, block in humanoids if points]
    if fitting:
        return max(fitting, key=lambda one: (one[0], *simplest(one[1])))[1], "compendium"
    creatures = [block for block in blocks if phrase and phrase[-1] in names[block["slug"]]]
    if creatures:
        return max(creatures, key=simplest), "compendium"
    for block in blocks:
        if block["slug"] == generic:
            return block, "template"
    raise LookupError(f"the pack's generic NPC {generic!r} isn't among its blocks")
