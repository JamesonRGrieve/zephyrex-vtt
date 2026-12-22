# SPDX-License-Identifier: AGPL-3.0-or-later
"""The fifth-edition SRD bridge: the SRD 5.2 rules (CC-BY-4.0) from the open fifth-edition Foundry system's
own packs, as a bridge reads a source system. Nothing is restated here:
documents come from the packs' _source YAML, and the character-creation rules (the six abilities,
the standard array, the random roll, the point costs) are parsed from the SRD's own text in the
content24 journal, and refused if that text no longer says them.

    python tools/foundry-bridge/srd5e.py --system <system checkout> --out srd5e.json --rules srd5e-rules.json
    python tools/foundry-bridge/srd5e.py --system <system checkout> --pack server/extensions/rpg_systems/packs/srd-5e.json

The bundle installs as a module (server/extensions/rpg_modules/Install.py, line "srd5e", system srd-5e).
Each document is keyed by Foundry's compendium UUID (Compendium.dnd5e.<pack>.Item.<_id>), the key the
wiki's compendium_import stores as compendium_source.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Optional

import yaml

LINE = "srd5e"
# The 2024 packs (SRD 5.2.1): classes with their subclasses and features, species and backgrounds
# (and species traits), feats, spells and equipment.
PACKS = ("classes24", "origins24", "feats24", "spells24", "equipment24")
# Which of the system's item types are traits in vtt, and of what kind (rpg_modules' "kinds" scheme): a
# character's origins and class, their spells, and each feat by what it belongs to (system.type.value).
KINDS = {
    "types": {"race": "species", "background": "background", "class": "class", "subclass": "subclass", "spell": "spell"},
    "fields": {
        "feat": {"path": ["type", "value"], "map": {"class": "class-feature", "race": "species-trait", "feat": "feat"}, "default": "feat"},
    },
}
CREATION_PAGE = "content24/chapter-2/character-creation.yml"


def _documents(root: Path, pack: str, problems: list[dict[str, str]]) -> Iterator[dict[str, Any]]:
    base = root / "packs" / "_source" / pack
    if not base.is_dir():
        problems.append({"pack": pack, "problem": "no _source directory"})
        return
    for path in sorted(base.rglob("*.yml")):
        if path.name == "_folder.yml":
            continue
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            problems.append({"pack": pack, "file": str(path.relative_to(base)), "problem": str(error)})
            continue
        if isinstance(document, dict) and document.get("_id") and document.get("type"):
            yield document


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _source(system: dict[str, Any]) -> dict[str, Any]:
    source = system.get("source") if isinstance(system.get("source"), dict) else {}
    return {"provenance": "srd", "book": source.get("book") or None, "page": source.get("page") or None}


def extract(root: Path) -> dict[str, Any]:
    """Every document of the 2024 packs as a bundle entry, keyed by its compendium UUID."""
    problems: list[dict[str, str]] = []
    documents = []
    for pack in PACKS:
        for document in _documents(root, pack, problems):
            system = document.get("system") or {}
            documents.append(
                {
                    "line": LINE,
                    "id": f"Compendium.dnd5e.{pack}.Item.{document['_id']}",
                    "foundry_id": document["_id"],
                    "name": document["name"],
                    "foundry_class": "Item",
                    "type": document["type"],
                    "pack": pack,
                    "category": pack,
                    "homebrew": False,
                    "conversion": False,
                    "img": document.get("img"),
                    "source": _source(system),
                    "system": system,
                    "items": [],
                    "hash": _hash({"name": document["name"], "img": document.get("img"), "system": system}),
                }
            )
    return {
        "line": LINE,
        "system": "srd-5e",
        "name": "SRD 5.2 content",
        "slug": "srd5e",
        # The SRD is open content (CC-BY-4.0): installed once for the whole instance, every account
        # reads it (rpg_modules.Install). A private book's bundle leaves this out and stays its owner's.
        "licence": "CC-BY-4.0",
        "visibility": "instance",
        "kinds": KINDS,
        "packs": list(PACKS),
        "documents": documents,
        "problems": problems,
    }


def _plain(value: Any) -> str:
    def walk(node: Any) -> Iterator[str]:
        if isinstance(node, dict):
            for child in node.values():
                yield from walk(child)
        elif isinstance(node, list):
            for child in node:
                yield from walk(child)
        elif isinstance(node, str):
            yield node

    text = re.sub(r"<[^>]+>", " ", " ".join(walk(value)))
    return re.sub(r"\s+", " ", html.unescape(text))


class RulesTextError(ValueError):
    """The SRD's creation text no longer says what the rules step reads from it."""


def rules(root: Path) -> dict[str, Any]:
    """The character-creation rules, parsed from the SRD's own words (content24, Character Creation)."""
    page = root / "packs" / "_source" / CREATION_PAGE
    text = _plain(yaml.safe_load(page.read_text(encoding="utf-8")))

    def find(pattern: str, what: str) -> re.Match[str]:
        found = re.search(pattern, text)
        if found is None:
            raise RulesTextError(f"the SRD's creation text no longer states {what}")
        return found

    array = find(r"Standard Array\. Use the following six scores for your abilities: ([\d, ]+)\.", "the standard array")
    roll = find(r"Random Generation\. Roll \[\[/r (\w+)\]\].*?Do this (\w+) more times", "the random generation")
    pool = find(r"You have (\d+) points to spend on your ability scores", "the point-buy pool")
    costs = find(r"Ability Score Point Costs Score Cost ((?:\d+ \d+ ?)+)", "the point-cost table")
    abilities = find(r"assign them to ([A-Z][a-z]+(?:, [A-Z][a-z]+)*,? and [A-Z][a-z]+)", "the six abilities")
    by_class = find(r"Standard Array by Class Class Str\. Dex\. Con\. Int\. Wis\. Cha\. ((?:@UUID\[[^\]]+\]\{[A-Za-z]+\} (?:\d+ ){5}\d+ ?)+)", "the Standard Array by Class table")
    pairs = costs.group(1).split()
    names = [name.strip() for name in re.split(r",\s*(?:and\s+)?|\s+and\s+", abilities.group(1)) if name.strip()]
    standard = sorted((int(score) for score in array.group(1).replace(" ", "").split(",") if score), reverse=True)
    # Each class's row: its six scores in the abilities' order, keyed by the class's compendium UUID.
    placed: dict[str, dict[str, Any]] = {}
    for uuid, name, row in re.findall(r"@UUID\[([^\]]+)\]\{([A-Za-z]+)\} ((?:\d+ ){5}\d+)", by_class.group(1)):
        scores = [int(score) for score in row.split()]
        if sorted(scores, reverse=True) != standard:
            raise RulesTextError(f"the Standard Array by Class row for {name} isn't the standard array")
        placed[uuid] = {"name": name, "scores": dict(zip((one.lower() for one in names), scores))}
    extra = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}.get(roll.group(2), 0)
    return {
        "line": LINE,
        "source": {"book": "SRD 5.2.1", "page": "Character Creation", "pack": "dnd5e.content24"},
        "abilities": [{"slug": name.lower(), "name": name, "short": name[:3].upper()} for name in names],
        "ability_methods": {
            "standard_array": [int(score) for score in array.group(1).replace(" ", "").split(",") if score],
            # The SRD's suggested placement of the standard array for each class (Step 3).
            "standard_array_by_class": placed,
            "roll": {"formula": roll.group(1), "count": 1 + extra},
            "point_buy": {
                "pool": int(pool.group(1)),
                "costs": {pairs[index]: int(pairs[index + 1]) for index in range(0, len(pairs) - 1, 2)},
            },
        },
    }


# Where the test rules are stated in the SRD's own text (content24, chapter 1).
D20_PAGE = "content24/chapter-1/d20-tests.yml"
PLAYING_PAGE = "content24/chapter-1/playing-the-game.yml"
COMBAT_PAGE = "content24/chapter-1/combat.yml"
LEGAL_PAGE = "content24/legal-information.yml"
_ABILITY = "(Strength|Dexterity|Constitution|Intelligence|Wisdom|Charisma)"
_NUMBER = r"([+−-]?\d+)"


def _number(text: str) -> int:
    return int(text.replace("−", "-").replace("+", ""))


def _range(text: str) -> tuple[int, int]:
    low, _, high = text.partition("–")
    return int(low), int(high or low)


# The SRD's creatures by type (actors24's folders); companions, conjurations, summons, magic items,
# premades and vehicles are a spell's or a player's, not a creature to meet.
CREATURE_FOLDERS = (
    "aberration", "beast", "celestial", "construct", "dragon", "elemental", "fey", "fiend", "giant",
    "humanoid", "monstrosity", "ooze", "plant", "swarm", "undead",
)


def _skill_keys(root: Path) -> dict[str, str]:
    """dnd5e's own skill abbreviations (module/config.mjs: acr → acrobatics) as pack skill slugs."""
    config = (root / "module" / "config.mjs").read_text(encoding="utf-8")
    found = re.findall(r'(\w{3}): \{\s*label: "DND5E\.Skill\w+",\s*ability: "\w+",\s*fullKey: "(\w+)"', config)
    if not found:
        raise RulesTextError("dnd5e's config no longer lists its skills with their full keys")
    return {short: re.sub(r"([a-z])([A-Z])", r"\1-\2", full).lower() for short, full in found}


# The Foundry system's weapon property keys, by the SRD's own names for them.
WEAPON_PROPERTIES = {
    "amm": "ammunition", "fin": "finesse", "hvy": "heavy", "lgt": "light", "lod": "loading",
    "rch": "reach", "thr": "thrown", "two": "two-handed", "ver": "versatile",
}
WEAPON_CATEGORIES = {"simpleM": ("simple", True), "martialM": ("martial", True), "simpleR": ("simple", False), "martialR": ("martial", False)}
ARMOR_CATEGORIES = {"light": "light", "medium": "medium", "heavy": "heavy", "shield": "shield"}
# The system's proficiency keys, as the pack names them: a weapon category, or an armor category.
PROFICIENCY_KEYS = {"weapon:sim": "simple", "weapon:mar": "martial", "armor:lgt": "light", "armor:med": "medium", "armor:hvy": "heavy", "armor:shl": "shield"}


def _price(system: dict[str, Any]) -> Optional[dict[str, Any]]:
    """An item's price as its document states it: {value, denomination}; None when it has none."""
    price = system.get("price") or {}
    if not price.get("value"):
        return None
    return {"value": price["value"], "denomination": str(price.get("denomination") or "gp")}


def _dice(part: dict[str, Any]) -> Optional[str]:
    """A damage part (number, denomination) as dice notation, or None when it has none."""
    if not part or not part.get("number") or not part.get("denomination"):
        return None
    return f"{int(part['number'])}d{int(part['denomination'])}"


def _weapon(document: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A weapon document as the pack's weapon: its category, melee or ranged, damage, properties and
    range, as the system's own data states them; None when it isn't a simple or martial weapon."""
    system = document.get("system") or {}
    category = WEAPON_CATEGORIES.get(((system.get("type") or {}).get("value")) or "")
    damage = system.get("damage") or {}
    dice = _dice(damage.get("base") or {})
    if category is None or dice is None:
        return None
    attack = next((one for one in (system.get("activities") or {}).values() if one.get("type") == "attack"), {})
    ability = ((attack.get("attack") or {}).get("ability")) or None
    distance = system.get("range") or {}
    return {
        "name": document["name"],
        "category": category[0],
        "melee": category[1],
        "damage": dice,
        "damage_type": next(iter((damage.get("base") or {}).get("types") or []), None),
        "versatile": _dice(damage.get("versatile") or {}),
        "properties": sorted(WEAPON_PROPERTIES[key] for key in system.get("properties") or [] if key in WEAPON_PROPERTIES),
        "range": {"normal": distance.get("value"), "long": distance.get("long")} if distance.get("value") else None,
        # The attack's ability when its document names one; none is the rules' default
        # (Strength in melee, Dexterity at range, either for a finesse weapon).
        "ability": ability,
    }


def unarmed_strike(root: Path) -> dict[str, Any]:
    """The Unarmed Strike every creature can make (Rules Glossary › Unarmed Strike), as the pack's
    weapon: the system's own item (equipment24 › Unarmed Strike, a natural weapon it is proficient
    with), whose damage is a flat number plus the attack's modifier ("1 + @mod"), bludgeoning."""
    path = root / "packs" / "_source" / "equipment24" / "weapons" / "unarmed-strike.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    system = (document or {}).get("system") or {}
    base = (system.get("damage") or {}).get("base") or {}
    flat = re.fullmatch(r"\s*(\d+)\s*\+\s*@mod\s*", str(base.get("bonus") or ""))
    if document is None or ((system.get("type") or {}).get("value")) != "natural" or flat is None or base.get("number"):
        raise RulesTextError("the equipment pack's Unarmed Strike is no longer a natural weapon of 1 + modifier")
    return {
        "slug": path.stem,
        "name": document["name"],
        "category": "natural",
        "melee": True,
        "damage": flat.group(1),
        "damage_type": next(iter(base.get("types") or []), None),
        "versatile": None,
        "properties": [],
        "range": None,
        "ability": None,
        "uuid": f"Compendium.dnd5e.equipment24.Item.{document['_id']}",
        # Its other two effects, Grapple and Shove (Zephyrex RPG, scen200: a trip had no action to resolve as).
        "options": unarmed_options(root),
    }


def improvised_weapon(root: Path) -> dict[str, Any]:
    """The Improvised Weapon any creature can swing or throw (Rules Glossary › Improvised Weapons), as
    the pack's weapon: no Proficiency Bonus, its damage die on a hit (a type the GM thinks fits, so
    none here), and a thrown range. Read from the glossary's own page."""
    path = root / "packs" / "_source" / "content24" / "appendices" / "rules-glossary.yml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    page = next((one for one in document.get("pages") or [] if one.get("name") == "Improvised Weapons"), None)
    text = _plain((page or {}).get("text") or {})
    found = re.search(
        r"An improvised weapon is an object wielded as a makeshift weapon\b.*? An improvised weapon follows the rules below\. "
        r"Proficiency\. Don[’']t add your Proficiency Bonus to attack rolls with an improvised weapon\. "
        r"Damage\. On a hit, the weapon deals \[\[/damage (\d+d\d+)\]\] damage of a type the GM thinks is appropriate for the object\. "
        r"Range\. If you throw the weapon, it has a normal range of (\d+) feet and a long range of (\d+) feet\.",
        text,
    )
    if page is None or found is None:
        raise RulesTextError("the Rules Glossary no longer states Improvised Weapons as the pack reads them")
    return {
        "slug": "improvised-weapon",
        "name": "Improvised Weapon",
        "category": "improvised",
        "melee": True,
        "damage": found.group(1),
        "damage_type": None,
        "versatile": None,
        "properties": ["thrown"],
        "range": {"normal": int(found.group(2)), "long": int(found.group(3))},
        "ability": None,
        "proficient": False,
        "uuid": f"Compendium.dnd5e.content24.JournalEntry.{document['_id']}.JournalEntryPage.{page['_id']}",
        "cite": "Rules Glossary › Improvised Weapons",
    }


_COUNT = {"one": 1, "two": 2}


def unarmed_options(root: Path) -> dict[str, Any]:
    """Unarmed Strike's Grapple and Shove (Rules Glossary › Unarmed Strike), parsed from the SRD's text:
    the target saves with Strength or Dexterity, its choice, against 8 + the attacker's Strength
    modifier and Proficiency Bonus; a failed save gives the condition (Grappled), or the push or
    the condition (Prone); neither works on a target more than one size larger, and a grapple needs
    a free hand."""
    glossary = _plain(yaml.safe_load((root / "packs" / "_source" / "content24" / "appendices" / "rules-glossary.yml").read_text(encoding="utf-8")))
    save = _ABILITY + r" or " + _ABILITY + r" saving throw \(it chooses which\)"
    dc = r"equals (\d+) plus your " + _ABILITY + r" modifier and Proficiency Bonus\."
    grapple = re.search(
        r"Grapple\. The target must succeed on a " + save + r", or it has the @UUID\[[^\]]+\]\{(\w+)\} condition\. "
        r"The DC for the saving throw and any escape attempts " + dc + r" This grapple is possible only if the target is no more than "
        r"(\w+) size larger than you and if you have a hand free",
        glossary,
    )
    shove = re.search(
        r"Shove\. The target must succeed on a " + save + r", or you either push it (\d+) feet away or cause it to have the "
        r"@UUID\[[^\]]+\]\{(\w+)\} condition\. The DC for the saving throw " + dc + r" This shove is possible only if the target is no "
        r"more than (\w+) size larger than you",
        glossary,
    )
    if grapple is None or shove is None or grapple.group(6) not in _COUNT or shove.group(7) not in _COUNT:
        raise RulesTextError("the SRD's Unarmed Strike no longer states its Grapple and Shove as the pack reads them")
    # Ending a Grapple (Rules References): the Grappled creature's action, an Athletics or Acrobatics
    # check against the escape DC; it also ends when the grappler is Incapacitated or the two are
    # farther apart than the grapple's range.
    references = _plain(yaml.safe_load((root / "packs" / "_source" / "content24" / "appendices" / "appendix-d-rule-references.yml").read_text(encoding="utf-8")))
    ending = re.search(
        r"Ending a Grapple\. A Grappled creature can use its action to make a \[\[/check (\w+)\]\] or \[\[/check (\w+)\]\] against the "
        r"grapple[’']s escape DC, ending the condition on itself on a success\. The condition also ends if the grappler has the "
        r"(\w+) condition or if the distance between the Grappled target and the grappler exceeds the grapple[’']s range\.",
        references,
    )
    keys = _skill_keys(root)
    if ending is None or ending.group(1) not in keys or ending.group(2) not in keys:
        raise RulesTextError("the SRD's Ending a Grapple no longer reads as the pack reads it")

    def dc_of(found: re.Match[str], at: int) -> dict[str, Any]:
        return {"base": int(found.group(at)), "ability": found.group(at + 1).lower(), "proficiency": True}

    return {
        "grapple": {
            "save": [grapple.group(1).lower(), grapple.group(2).lower()],
            "condition": grapple.group(3),
            "dc": dc_of(grapple, 4),
            "larger_by_at_most": _COUNT[grapple.group(6)],
            "free_hand": True,
            # The escape: its action, the better of these skill checks against the grapple's DC.
            "escape": {
                "action": True,
                "checks": [keys[ending.group(1)], keys[ending.group(2)]],
                "ends_if_grappler": ending.group(3),
                "ends_beyond_range": True,
                "cite": "Rules References › Ending a Grapple",
            },
        },
        "shove": {
            "save": [shove.group(1).lower(), shove.group(2).lower()],
            "push_ft": int(shove.group(3)),
            "condition": shove.group(4),
            "dc": dc_of(shove, 5),
            "larger_by_at_most": _COUNT[shove.group(7)],
        },
        "cite": "Rules Glossary › Unarmed Strike",
    }


def sizes(root: Path) -> list[str]:
    """The system's creature sizes, smallest first (module/config.mjs actorSizes: tiny … grg), the
    keys a stat block's size uses."""
    config = (root / "module" / "config.mjs").read_text(encoding="utf-8")
    body = re.search(r"actorSizes\s*=\s*\{(.*?)\n\};", config, re.S)
    found = re.findall(r"^\s+(\w+):\s*\{", body.group(1), re.M) if body else []
    if len(found) != 6:
        raise RulesTextError("dnd5e's config no longer lists six creature sizes")
    return found


def weapons(root: Path) -> list[dict[str, Any]]:
    """The SRD's simple and martial weapons (the 2024 equipment pack, its non-magical ones), keyed by
    slug with their compendium UUID: what a character's carried weapon attacks with."""
    found = []
    for path in sorted((root / "packs" / "_source" / "equipment24" / "weapons").rglob("*.yml")):
        if path.name == "_folder.yml":
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not document or document.get("type") != "weapon" or "mgc" in ((document.get("system") or {}).get("properties") or []):
            continue
        weapon = _weapon(document)
        if weapon is not None:
            system = document.get("system") or {}
            found.append({
                "slug": path.stem,
                **weapon,
                # What it is for a proficiency that names it ("weapon:mar:rapier"), and what it costs
                # (the pack's weapons only; a stat block's attacks carry neither).
                "base_item": ((system.get("type") or {}).get("baseItem")) or None,
                "price": _price(system),
                "uuid": f"Compendium.dnd5e.equipment24.Item.{document['_id']}",
            })
    if not found:
        raise RulesTextError("the equipment pack no longer holds the SRD's weapons")
    return found


def armor(root: Path) -> list[dict[str, Any]]:
    """The SRD's armor and shield (the 2024 equipment pack, its non-magical ones): category, base
    Armor Class, the cap on the Dexterity modifier it adds, and price, for what a character's starting gold buys (rpg_builder)."""
    found = []
    for path in sorted((root / "packs" / "_source" / "equipment24" / "armor").rglob("*.yml")):
        if path.name == "_folder.yml" or "magical" in path.relative_to(root / "packs" / "_source" / "equipment24" / "armor").parts:
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        system = (document or {}).get("system") or {}
        category = ARMOR_CATEGORIES.get(((system.get("type") or {}).get("value")) or "")
        if not document or category is None or "mgc" in (system.get("properties") or []):
            continue
        found.append(
            {
                "slug": path.stem,
                "name": document["name"],
                "category": category,
                "ac": int((system.get("armor") or {}).get("value") or 0),
                # The most of the Dexterity modifier it adds to AC: none (null) uncapped, 0 none at all.
                "dex_cap": None if (system.get("armor") or {}).get("dex") is None else int(system["armor"]["dex"]),
                "price": _price(system),
                "uuid": f"Compendium.dnd5e.equipment24.Item.{document['_id']}",
            }
        )
    if not found:
        raise RulesTextError("the equipment pack no longer holds the SRD's armor")
    return found


def tools(root: Path, abilities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SRD's tools (the 2024 equipment pack's tools: artisan's and the others): the ability a
    check with it uses, and the key a class's or background's Trait advancement grants it by
    ("tool:thief", read by rpg_builder's Pregen from the module's own documents), for a tool check
    (rpg_dice) and the proficiencies a character starts with."""
    short = {one["short"].lower(): one["slug"] for one in abilities}
    base = root / "packs" / "_source" / "equipment24" / "tools"
    found = []
    for path in sorted(base.rglob("*.yml")):
        if path.name == "_folder.yml":
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        system = document.get("system") or {}
        key = (system.get("type") or {}).get("baseItem")
        ability = short.get(str(system.get("ability") or ""))
        if not key or ability is None:
            continue
        found.append(
            {
                "slug": system.get("identifier") or path.stem,
                "name": document["name"],
                "key": key,
                "ability": ability,
                "category": path.parent.name,
                "uuid": f"Compendium.dnd5e.equipment24.Item.{document['_id']}",
            }
        )
    if not any(one["key"] == "thief" for one in found):
        raise RulesTextError("the equipment pack no longer holds the SRD's tools as the pack reads them")
    return found


def _natural(document: dict[str, Any]) -> Optional[dict[str, Any]]:
    """A creature's natural weapon (a Slam, a Bite, a Claw) as the pack's weapon: melee or ranged as its
    attack states (else by whether it has a long range), its damage, range and ability."""
    system = document.get("system") or {}
    if ((system.get("type") or {}).get("value")) != "natural":
        return None
    damage = system.get("damage") or {}
    dice = _dice(damage.get("base") or {})
    if dice is None:
        return None
    attack = next((one for one in (system.get("activities") or {}).values() if one.get("type") == "attack"), {})
    kind = (((attack.get("attack") or {}).get("type")) or {}).get("value") or ""
    distance = system.get("range") or {}
    melee = kind == "melee" or (kind != "ranged" and not distance.get("long"))
    found = {
        "name": document["name"],
        "category": "natural",
        "melee": melee,
        "damage": dice,
        "damage_type": next(iter((damage.get("base") or {}).get("types") or []), None),
        "versatile": None,
        "properties": [],
        "range": None if melee else {"normal": distance.get("value"), "long": distance.get("long")},
        "ability": ((attack.get("attack") or {}).get("ability")) or None,
    }
    # A melee attack's reach in feet when its block states one ("Reach 10 ft."); none is a creature's own.
    if melee and distance.get("reach"):
        found["reach"] = int(distance["reach"])
    return found


def _armor_class(document: dict[str, Any]) -> Optional[int]:
    """A block's Armor Class: its flat value where it states one, else as the system's default
    calculation reads the block (its equipped armour's base plus the Dexterity modifier, capped by
    the armour; 10 plus Dexterity without armour; an equipped shield's bonus on top)."""
    system = document.get("system") or {}
    ac = (system.get("attributes") or {}).get("ac") or {}
    if ac.get("flat") is not None:
        return int(ac["flat"])
    if ac.get("calc") not in (None, "default"):
        return None
    dex = (int(((system.get("abilities") or {}).get("dex") or {}).get("value") or 10) - 10) // 2
    worn = [
        item for item in document.get("items") or []
        if item.get("type") == "equipment" and (item.get("system") or {}).get("equipped")
    ]
    armour = next((one for one in worn if ((one["system"].get("type") or {}).get("value")) in ("light", "medium", "heavy")), None)
    shield = sum(int((one["system"].get("armor") or {}).get("value") or 0) for one in worn if ((one["system"].get("type") or {}).get("value")) == "shield")
    if armour is None:
        return 10 + dex + shield
    stated = armour["system"].get("armor") or {}
    cap = stated.get("dex")
    return int(stated.get("value") or 10) + (dex if cap is None else min(dex, int(cap))) + shield


def _multiattack(document: dict[str, Any]) -> Optional[str]:
    """A block's Multiattack text, plain: its references resolved to what they name (the creature's
    name; an item by its label, its name, or its id among the block's own items; a linked spell by its
    label). None when it has no Multiattack, or a reference names nothing (the text is then unsure)."""
    items = document.get("items") or []
    source = next((item for item in items if item.get("name") == "Multiattack"), None)
    if source is None:
        return None
    text = str(((source.get("system") or {}).get("description") or {}).get("value") or "")
    by_id = {str(item.get("_id")): str(item.get("name")) for item in items}
    unresolved = False

    def item(match: re.Match[str]) -> str:
        nonlocal unresolved
        label, reference = match.group(2), match.group(1).strip()
        if label:
            return f" {label} "
        if reference.startswith("."):
            name = by_id.get(reference[1:].split(".")[0])
        else:
            # A name, or an item's id without its dot (the treant's "mmSlam0000000000").
            name = by_id.get(reference.split(".")[0]) or reference or None
        if name is None:
            unresolved = True
            return " "
        return f" {name} "

    text = re.sub(r"\[\[lookup @name(?: lowercase)?\]\](?:\{[^}]*\})?", f" {str(document['name']).lower()} ", text)
    text = re.sub(r"\[\[/item([^\]]*)\]\](?:\{([^}]*)\})?", item, text)
    text = re.sub(r"@UUID\[[^\]]*\]\{([^}]*)\}", r" \1 ", text)
    text = re.sub(r"\s+([.,;:])", r"\1", re.sub(r"\s+", " ", _plain(text))).strip()
    text = re.sub(r"\.(?=[A-Z])", ". ", text)
    return None if unresolved or "{" in text else text


def _walk_speed(attributes: dict[str, Any]) -> Optional[int]:
    """A stat block's Speed on the map in feet: its walk Speed, or its Fly Speed when that is faster (a
    Ghost: 5 feet walking, 40 flying), as its document states them; None when it states neither."""
    movement = attributes.get("movement") or {}
    found = []
    for kind in ("walk", "fly"):
        try:
            if movement.get(kind) not in (None, ""):
                found.append(int(float(movement[kind])))
        except (TypeError, ValueError):
            continue
    return max(found) if found else None


def npc_stat_blocks(root: Path, abilities: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The SRD's creature stat blocks, every type (the humanoids: Commoner, Guard, Bandit…; the
    monsters: Animated Armor, Ghoul, Ghost…), as the 2024 actor pack states them: the creature type,
    ability scores, skill proficiencies (1, or 2 for Expertise), hit points, armour class, challenge
    rating, its weapon attacks, natural ones included, and the conditions it is immune to. Nothing is
    adjusted."""
    skills = _skill_keys(root)
    short = {one["short"].lower(): one["slug"] for one in abilities}
    blocks = []
    paths = sorted(
        (path for folder in CREATURE_FOLDERS for path in (root / "packs" / "_source" / "actors24" / folder).rglob("*.yml")),
        key=lambda path: path.stem,
    )
    for path in paths:
        if path.name == "_folder.yml":
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        system = document.get("system") or {}
        if document.get("type") != "npc":
            continue
        scores = {short[key]: int(value["value"]) for key, value in (system.get("abilities") or {}).items() if key in short}
        if len(scores) != len(abilities):
            raise RulesTextError(f"{document.get('name')} doesn't give all six ability scores")
        attributes = system.get("attributes") or {}
        blocks.append(
            {
                "slug": path.stem,
                "name": document["name"],
                "type": path.relative_to(root / "packs" / "_source" / "actors24").parts[0],
                "cr": (system.get("details") or {}).get("cr"),
                "abilities": scores,
                "skills": {skills[key]: int(value["value"]) for key, value in (system.get("skills") or {}).items() if key in skills and value.get("value")},
                "hp": (attributes.get("hp") or {}).get("max"),
                "ac": _armor_class(document),
                # Its Speed in feet, walking or flying, whichever is faster (rpg_combat: how far it moves on its
                # turn); none when it has neither.
                "speed": _walk_speed(attributes),
                # Its size (the system's key: tiny, sm, med, lg, huge, grg), for a grapple's or shove's limit.
                "size": (system.get("traits") or {}).get("size"),
                # The block's own weapon attacks (its items), as its document states them.
                "attacks": [
                    weapon for item in document.get("items") or [] if item.get("type") == "weapon" and (weapon := _weapon(item) or _natural(item))
                ],
                # The saving throws it is proficient in (its abilities' own marks).
                "saves": [short[key] for key, value in (system.get("abilities") or {}).items() if key in short and value.get("proficient")],
                # The conditions it can't be given (the system's keys: frightened, poisoned…).
                "condition_immunities": sorted(((system.get("traits") or {}).get("ci") or {}).get("value") or []),
                # Its Multiattack, as its text says it (rpg_combat.Multiattack reads the attacks from it).
                "multiattack": _multiattack(document),
                "uuid": f"Compendium.dnd5e.actors24.Actor.{document['_id']}",
            }
        )
    return blocks


def hit_dice(root: Path) -> dict[str, int]:
    """Each class's Hit Point Die (its sides), as the classes pack's documents state it."""
    found: dict[str, int] = {}
    for document in _documents(root, "classes24", []):
        if document.get("type") != "class":
            continue
        denomination = str(((document.get("system") or {}).get("hd") or {}).get("denomination") or "")
        if re.fullmatch(r"d\d+", denomination):
            found[document["name"]] = int(denomination[1:])
    if not found:
        raise RulesTextError("the classes pack no longer states each class's Hit Point Die")
    return found


def spell_slots(root: Path) -> dict[str, Any]:
    """A caster's spell slots (rpg_combat: a levelled spell spends one), from the system's own tables
    (module/config.mjs), which are the SRD's class tables' Spell Slots columns: a full caster's slots
    per spell level by caster level; a half or third caster's caster level is its class level divided
    (rounded up where the system says, as the 2024 rules give Paladins and Rangers slots at level 1);
    Pact Magic (a Warlock's) is its own table, its slots all of one level, regained on a Short Rest."""
    source = (root / "module" / "config.mjs").read_text(encoding="utf-8")
    table = re.search(r"SPELL_SLOT_TABLE = DND5E\.SPELL_SLOT_TABLE = \[(.*?)\n\];", source, re.S)
    if table is None:
        raise RulesTextError("the system no longer states its spell slot table")
    rows = [[int(one) for one in re.findall(r"\d+", row)] for row in re.findall(r"\[([\d, ]*)\]", table.group(1))]
    pact = re.search(r"pactCastingProgression = DND5E\.pactCastingProgression = \{(.*?)\n\};", source, re.S)
    if pact is None:
        raise RulesTextError("the system no longer states its Pact Magic table")
    pact_rows = {
        level: {"slots": int(slots), "level": int(slot_level)}
        for level, slots, slot_level in re.findall(r"(\d+): \{ slots: (\d+), level: (\d+) \}", pact.group(1))
    }
    progressions: dict[str, Any] = {}
    for kind, key, body in re.findall(r"(\w+): \{\s*label: \"DND5E\.SPELLCASTING\.METHODS\.(Spell|Pact)\.\w+\.label\",([^}]*)\}", source):
        divisor = re.search(r"divisor: (\d+)", body)
        progressions[kind] = {
            "divisor": int(divisor.group(1)) if divisor else 1,
            "round_up": "roundUp: true" in body,
            "table": "pact" if key == "Pact" else "slots",
        }
    if len(rows) != 20 or not pact_rows or "full" not in progressions or "pact" not in progressions:
        raise RulesTextError("the system's spell slot tables no longer read as a full caster's 20 levels and Pact Magic")
    return {
        "slots_by_caster_level": rows,
        "pact_by_level": pact_rows,
        "progressions": progressions,
        "pact_recovers_on": "short",
        "cite": "Character Classes › each spellcasting class's Features table (Spell Slots per Spell Level; Pact Magic)",
    }


def consumables(root: Path) -> list[dict[str, Any]]:
    """The SRD's consumables that heal (the Potions of Healing): their healing dice from the item's own
    heal activity, and whether using one spends it (the item's uses destroy it when empty)."""
    found = []
    for path in sorted((root / "packs" / "_source" / "equipment24").rglob("*.yml")):
        if path.name == "_folder.yml":
            continue
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not document or document.get("type") != "consumable":
            continue
        system = document.get("system") or {}
        heal = next((one for one in (system.get("activities") or {}).values() if one.get("type") == "heal"), None)
        healing = (heal or {}).get("healing") or {}
        dice = _dice(healing)
        if heal is None or dice is None:
            continue
        bonus = str(healing.get("bonus") or "").strip()
        if bonus and not re.fullmatch(r"\d+", bonus):
            continue  # a bonus the pack can't read as a number (a formula): left out rather than guessed
        uuid = f"Compendium.dnd5e.equipment24.Item.{document['_id']}"
        same = next((one for one in found if one["slug"] == path.stem), None)
        if same is not None:
            # One item in two of the pack's folders (adventuring gear and potions): one entry, both UUIDs.
            same["uuids"].append(uuid)
            continue
        found.append({
            "slug": path.stem,
            "name": document["name"],
            "healing": dice + (f"+{int(bonus)}" if bonus and int(bonus) else ""),
            "spent_on_use": bool((system.get("uses") or {}).get("autoDestroy")),
            "uuids": [uuid],
        })
    if not found:
        raise RulesTextError("the equipment pack no longer holds a healing potion")
    return found


def starting_equipment(root: Path) -> dict[str, Any]:
    """Each class's and background's starting equipment, its first option (A) taken: the items by
    name and count, its coins, the choices it leaves (a holy focus, a weapon of a kind), and the
    options it passes over (the other kit, or the gold instead), from the documents' own
    startingEquipment. Option A is the builder's default, as fixed hit points are over rolling."""
    names: dict[str, str] = {}
    for document in _documents(root, "equipment24", []):
        names[f"Compendium.dnd5e.equipment24.Item.{document['_id']}"] = str(document["name"])

    def resolve(document: dict[str, Any]) -> Optional[dict[str, Any]]:
        system = document.get("system") or {}
        entries = system.get("startingEquipment") or []
        if not entries:
            return None
        children: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            children.setdefault(str(entry.get("group") or ""), []).append(entry)
        for kids in children.values():
            kids.sort(key=lambda one: int(one.get("sort") or 0))
        out: dict[str, Any] = {"items": [], "coins": {}, "choices": [], "passed_over": []}

        def walk(entry: dict[str, Any]) -> None:
            kind = entry.get("type")
            kids = children.get(str(entry.get("_id")), [])
            if kind == "OR":
                if kids:
                    walk(kids[0])
                    if len(kids) > 1:
                        out["passed_over"].append(f"{len(kids) - 1} other option{'s' if len(kids) > 2 else ''}")
            elif kind == "AND":
                for kid in kids:
                    walk(kid)
            elif kind == "linked":
                name = names.get(str(entry.get("key") or ""))
                if name is None:
                    out["choices"].append(f"an item the equipment pack doesn't hold ({entry.get('key')})")
                else:
                    out["items"].append({"name": name, "count": int(entry.get("count") or 1)})
            elif kind == "currency":
                key = str(entry.get("key") or "gp")
                out["coins"][key] = out["coins"].get(key, 0) + int(entry.get("count") or 0)
            else:
                out["choices"].append(" ".join(str(part) for part in (entry.get("key"), kind) if part))

        for root_entry in children.get("", []):
            walk(root_entry)
        if system.get("wealth"):
            out["passed_over"].append(f"{system['wealth']} GP instead")

        # Every option, for a builder that lets the player choose (Zephyrex RPG, 2026-12-09): each kit
        # the top-level OR offers (one when there is none), then the gold instead, labelled A, B, C…
        roots = children.get("", [])
        kits = children.get(str(roots[0].get("_id")), []) if len(roots) == 1 and roots[0].get("type") == "OR" else [None]
        options: list[dict[str, Any]] = []
        for kit in kits:
            saved = {key: out[key] for key in ("items", "coins", "choices", "passed_over")}
            out.update(items=[], coins={}, choices=[], passed_over=[])
            for entry in [kit] if kit is not None else roots:
                walk(entry)
            options.append({"items": out["items"], "coins": out["coins"], "choices": out["choices"]})
            out.update(saved)
        if system.get("wealth"):
            options.append({"items": [], "coins": {"gp": int(system["wealth"])}, "choices": [], "gold": True})
        out["options"] = [{"label": chr(ord("A") + index), **option} for index, option in enumerate(options)]
        return out

    def proficient(document: dict[str, Any]) -> list[str]:
        """The weapons and armor a class's first level makes its own (the primary class's, as a
        character starts): categories, and a martial weapon named on its own ("martial:rapier")."""
        advancement = (document.get("system") or {}).get("advancement") or []
        if isinstance(advancement, dict):
            advancement = list(advancement.values())
        found: list[str] = []
        for one in advancement:
            if not isinstance(one, dict) or one.get("type") != "Trait" or one.get("level") != 1:
                continue
            configuration = one.get("configuration") or {}
            if configuration.get("mode") not in (None, "default") or one.get("classRestriction") not in (None, "primary"):
                continue
            for key in configuration.get("grants") or []:
                parts = str(key).split(":")
                if ":".join(parts[:2]) in PROFICIENCY_KEYS:
                    found.append(":".join([PROFICIENCY_KEYS[":".join(parts[:2])], *parts[2:]]))
        return sorted(dict.fromkeys(found))

    found: dict[str, Any] = {"classes": {}, "backgrounds": {}}
    for pack, kind, key in (("classes24", "class", "classes"), ("origins24", "background", "backgrounds")):
        for document in _documents(root, pack, []):
            if document.get("type") != kind:
                continue
            resolved = resolve(document)
            if resolved is not None:
                if kind == "class":
                    resolved["proficient"] = proficient(document)
                found[key][document["name"]] = resolved
    if not found["classes"] or not found["backgrounds"]:
        raise RulesTextError("the classes and backgrounds no longer state their starting equipment")
    return found


# The operator's homebrew treasure rule (2026-11-29, "Homebrew table (Recommended)"): the SRD 5.2.1 has no
# treasure tables, so the chances and the coins are house rules; what is rolled on is the SRD's own.
LOCATION_LOOT_RULE = {
    "trinket_chance": 1.0,
    "trade_goods_chance": 0.5,
    "trade_goods_max_weight_lb": 10,
    "magic_item_chance": 0.1,
    "coins": {"formula": "1d6*10*@level", "currency": "gp"},
}
RARITIES = {"Common": "common", "Uncommon": "uncommon", "Rare": "rare", "Very Rare": "veryRare", "Legendary": "legendary"}


def location_loot(root: Path) -> dict[str, Any]:
    """Generated location loot (rpg_dice roll_location_loot), labelled homebrew: the operator's chances
    and coins over the SRD's own tables: the Trinkets table, the trade goods a hand can carry, and a
    magic item of the rarity the SRD's Random Magic Item Rarity by Level gives."""
    source = root / "packs" / "_source"
    trinkets = yaml.safe_load((source / "tables24" / "creating-a-character" / "trinkets.yml").read_text(encoding="utf-8"))
    table = [{"range": list(one["range"]), "text": _plain(one.get("description") or one.get("text") or one.get("name"))} for one in trinkets["results"]]
    goods = []
    for document in _documents(root, "tradegoods", []):
        system = document.get("system") or {}
        weight = float(((system.get("weight") or {}).get("value")) or 0)
        if weight <= LOCATION_LOOT_RULE["trade_goods_max_weight_lb"]:
            goods.append({"name": document["name"], "price": system.get("price"), "weight_lb": weight})
    bands = []
    for path in sorted((source / "tables24" / "magic-items" / "random-magic-item-rarity-by-level").glob("level-*.yml")):
        band = yaml.safe_load(path.read_text(encoding="utf-8"))
        low, high = _range(str(band["name"]).replace("Level ", "").replace("-", "–"))
        results = [{"range": list(one["range"]), "rarity": RARITIES[_plain(one.get("description") or one.get("text") or one.get("name"))]} for one in band["results"]]
        bands.append({"levels": [low, high], "die": band.get("formula") or "1d100", "results": results})
    bands.sort(key=lambda one: one["levels"][0])
    by_rarity: dict[str, list[str]] = {}
    for document in _documents(root, "equipment24", []):
        rarity = (document.get("system") or {}).get("rarity")
        if rarity in RARITIES.values():
            by_rarity.setdefault(rarity, []).append(str(document["name"]))
    for names in by_rarity.values():
        names.sort()
    if len(table) != 100 or not goods or not bands or not by_rarity:
        raise RulesTextError("the trinkets, trade goods or magic item tables no longer read as they did")
    return {
        "homebrew": True,
        "label": "Homebrew (the operator, 2026-11-29): the SRD has no treasure tables. The chances, the coins and the trade goods' weight limit are house rules; the tables rolled on are the SRD's.",
        "rule": LOCATION_LOOT_RULE,
        "trinkets": {"die": trinkets.get("formula") or "1d100", "table": table, "cite": "Creating a Character › Trinkets (SRD 5.2.1)"},
        "trade_goods": {"goods": sorted(goods, key=lambda one: one["name"]), "cite": "Equipment › Trade Goods (SRD 5.1)"},
        "magic_items": {"rarity_by_level": bands, "by_rarity": by_rarity, "cite": "Magic Items › Random Magic Item Rarity by Level (SRD 5.2.1)"},
    }


def _ref(word: str) -> str:
    """A word the glossary may write plain or as a link (&Reference[Word], @UUID[…]{Word})."""
    return r"(?:&Reference\[" + word + r"\]|@UUID\[[^\]]+\]\{" + word + r"\}|" + word + r")"


def condition_effects(glossary: str) -> dict[str, Any]:
    """What Prone and Grappled do in a fight, parsed from the Rules Glossary's own text: Prone, its
    own attack rolls at Disadvantage, one against it at Advantage from within 5 feet and Disadvantage
    beyond, and righting itself costs half its Speed (not at Speed 0); Grappled, Speed 0, and its
    attack rolls at Disadvantage against anyone but the grappler."""
    prone = re.search(
        r"While you have the Prone condition, you experience the following effects\. Restricted Movement\. Your only movement options "
        r"are to crawl or to spend an amount of movement equal to half your " + _ref("Speed") + r" \(round down\) to right yourself and "
        r"thereby end the condition\. If your Speed is 0, you can[’']t right yourself\. Attacks Affected\. You have " + _ref("Disadvantage")
        + r" on attack rolls\. An attack roll against you has " + _ref("Advantage") + r" if the attacker is within (\d+) feet of you\. "
        r"Otherwise, that attack roll has Disadvantage\.",
        glossary,
    )
    grappled = re.search(
        r"While you have the Grappled condition, you experience the following effects\. Speed 0\. Your " + _ref("Speed")
        + r" is 0 and can[’']t increase\. Attacks Affected\. You have " + _ref("Disadvantage")
        + r" on attack rolls against any target other than the grappler\.",
        glossary,
    )
    if prone is None or grappled is None:
        raise RulesTextError("the SRD's Prone or Grappled condition no longer reads as the pack reads it")
    return {
        "Prone": {
            "own_attacks": "disadvantage",
            "attacked_within_ft": int(prone.group(1)),
            "attacked_within": "advantage",
            "attacked_beyond": "disadvantage",
            "stand_up": "half_speed",
            "stand_up_at_speed_0": False,
        },
        "Grappled": {"speed": 0, "attacks_not_at_grappler": "disadvantage"},
        "cite": "Rules Glossary › Prone; Grappled",
    }


def test_pack(root: Path) -> dict[str, Any]:
    """vtt's rules pack for the fifth-edition SRD 5.2 (rpg_systems/packs/srd-5e.json), parsed from its own text:
    a D20 Test (d20 + ability modifier + Proficiency Bonus if proficient, against a DC), the
    abilities and skills, the Typical Difficulty Classes, the modifier and Proficiency Bonus tables,
    the human-average score (for a creature with no sheet), and Initiative (a Dexterity check)."""

    def page(name: str) -> str:
        return _plain(yaml.safe_load((root / "packs" / "_source" / name).read_text(encoding="utf-8")))

    def find(text: str, pattern: str, what: str) -> re.Match[str]:
        found = re.search(pattern, text)
        if found is None:
            raise RulesTextError(f"the SRD no longer states {what}")
        return found

    d20, playing, combat, legal = page(D20_PAGE), page(PLAYING_PAGE), page(COMBAT_PAGE), page(LEGAL_PAGE)
    abilities = rules(root)["abilities"]
    by_name = {one["name"]: one["slug"] for one in abilities}

    table = find(d20, r"Skills Skill Ability Example Uses (.*?)(?: \d+\.\d+ dnd5e|$)", "the Skills table").group(1)
    skills = [
        {"slug": re.sub(r"[^a-z]+", "-", name.lower()).strip("-"), "name": name, "characteristic": by_name[ability],
         "specialist": False, "cite": "Playing the Game › D20 Tests › Skills"}
        for name, ability in re.findall(r"([A-Z][a-z]+(?: of)?(?: [A-Z][a-z]+)?) " + _ABILITY + r" ", table)
    ]
    if not skills or len({one["slug"] for one in skills}) != len(skills):
        raise RulesTextError("the SRD's Skills table no longer reads as one skill per row")
    # Each skill's key in the Foundry system's documents (skills:ath in a class's skill choices).
    keys = {slug: short for short, slug in _skill_keys(root).items()}
    for one in skills:
        if one["slug"] not in keys:
            raise RulesTextError(f"the Foundry system has no skill key for {one['name']}")
        one["key"] = keys[one["slug"]]

    classes = find(d20, r"Typical Difficulty Classes Task Difficulty DC ((?:[A-Z][a-z]+(?: [a-z]+)? \d+ ?)+)", "the Typical Difficulty Classes")
    difficulties: dict[str, Any] = {
        re.sub(r"\s+", "-", label.strip().lower()): int(dc)
        for label, dc in re.findall(r"([A-Z][a-z]+(?: [a-z]+)?) (\d+)", classes.group(1))
    }

    modifiers = find(playing, r"Ability Modifiers Score Modifier ((?:\d+(?:–\d+)? [+−]?\d+ ?)+)", "the Ability Modifiers table")
    for scores, modifier in re.findall(r"(\d+(?:–\d+)?) ([+−]?\d+)", modifiers.group(1)):
        low, high = _range(scores)
        if any((score - 10) // 2 != _number(modifier) for score in range(low, high + 1)):
            raise RulesTextError(f"the Ability Modifiers table gives {modifier} for {scores}, not (score − 10) / 2 rounded down")

    proficiency = find(d20, r"Proficiency Bonus Level or CR Bonus ((?:(?:Up to \d+|\d+–\d+) \+\d+ ?)+)", "the Proficiency Bonus table")
    by_level = [
        {"up_to": _range(levels.replace("Up to ", ""))[1], "bonus": _number(bonus)}
        for levels, bonus in re.findall(r"(Up to \d+|\d+–\d+) (\+\d+)", proficiency.group(1))
    ]
    find(d20, r"expertise\]? feature doubles the Proficiency Bonus", "that Expertise doubles the Proficiency Bonus")
    advantage = find(
        d20,
        r"roll (\w+) d20s, but you use the number from only one of them—the (higher|lower) one if you have Advantage or the (higher|lower) one if you have Disadvantage",
        "how Advantage and Disadvantage are rolled",
    )
    dice = {"two": 2, "three": 3}.get(advantage.group(1))
    both = find(
        d20,
        r"If circumstances cause a roll to have both Advantage and Disadvantage, the roll has neither of them, and you roll one d20\.",
        "that Advantage and Disadvantage on one roll cancel",
    )
    if dice is None:
        raise RulesTextError(f"Advantage rolls {advantage.group(1)} d20s, a count the pack can't read")
    average = find(playing, r"(\d+)–\d+ This represents the human average", "the human-average score")
    initiative = find(combat, r"they make a " + _ABILITY + r" check that determines their place in the Initiative order", "how Initiative is rolled")
    creation = page(CREATION_PAGE)
    steps = re.findall(r"Step (\d): ([A-Z][A-Za-z ]+?) text ", creation)
    origin = find(creation, r"origin involves choosing a @UUID\[[^\]]+\]\{(\w+)\}, a @UUID\[[^\]]+\]\{(\w+)\}", "what an origin is chosen from")
    picks = {"Choose a Class": ["class"], "Character Origin": [origin.group(1), origin.group(2)]}
    if [name for _, name in steps[:3]] != ["Choose a Class", "Character Origin", "Ability Scores"]:
        raise RulesTextError("the SRD's creation steps no longer begin class, origin, ability scores")
    equipment, damage_page = page("content24/chapter-6/equipment.yml"), page("content24/chapter-1/damage-and-healing.yml")
    bonus = find(
        creation,
        r"Melee attack bonus = (\w+) modifier \+ Proficiency Bonus Ranged attack bonus = (\w+) modifier \+ Proficiency Bonus",
        "a weapon's attack bonus",
    )
    finesse = find(equipment, r"Finesse When making an attack with a Finesse weapon, use your choice of your (\w+) or (\w+) modifier", "Finesse")
    find(damage_page, r"When attacking with a weapon, you add your ability modifier—the same modifier used for the attack roll—to the damage roll", "a weapon's damage modifier")
    natural = find(d20, r"If you roll a (\d+) on the d20 \(called a “natural \1”\) for an attack roll, the attack hits regardless", "a natural 20's hit")
    miss = find(d20, r"If you roll a (\d+) on the d20 \(a “natural \1”\) for an attack roll, the attack misses regardless", "a natural 1's miss")
    twice = find(damage_page, r"When you score a Critical Hit, you deal extra damage\. Roll the attack’s damage dice (twice)", "a Critical Hit's damage")
    # Who an attack can reach (rpg_combat: the targets combat_options offers on a scene's grid).
    references = page("content24/appendices/appendix-d-rule-references.yml")
    disadvantage = r"(?:&Reference\[)?Disadvantage\]?"
    reach = find(references, r"A creature has a (\d+)-foot reach and can thus attack targets within \1 feet when making a melee attack", "a creature's reach")
    longer = find(equipment, r"A Reach weapon adds (\d+) feet to your reach when you attack with it", "the Reach property")
    find(references, r"Your attack roll has " + disadvantage + r" when your target is beyond normal range, and you can’t attack a target beyond long range", "range")
    find(references, r"If a ranged attack, such as one made with a spell, has a single range, you can’t attack a target beyond this range", "a single range")
    # Moving on the grid (rpg_combat.Approach: a melee attack's move into reach, or the Dash toward it).
    actions = page("content24/chapter-1/actions.yml")
    find(combat, r"On your turn, you can move a distance equal to your (?:&Reference\[)?Speed\]? or less", "moving up to your Speed")
    squares = find(combat, r"a Speed of (\d+) feet translates into (\d+) squares", "a Speed in squares")
    find(actions, r"(?:&Reference\[)?Dash\]? For the rest of the turn, give yourself extra movement equal to your (?:&Reference\[)?Speed", "the Dash")
    find(references, r"You can’t willingly end a move in a space occupied by another creature", "ending a move in another creature's space")
    close = find(
        references,
        r"When you make a ranged attack roll with a weapon, a spell, or some other means, you have " + disadvantage
        + r" on the roll if you are within (\d+) feet of an enemy who can see you",
        "ranged attacks in close combat",
    )
    base_ac = find(
        creation, r"Without armor or a shield, your base Armor Class is (\d+) plus your (\w+) modifier", "the base Armor Class"
    )
    find(creation, r"Hit Points? (?:and|&) Hit (?:Point )?Dice|Hit Point maximum", "Hit Points")
    fixed = find(
        creation,
        r"Fixed Hit Points by Class Class Hit Points per Level ((?:[A-Z][a-z]+(?:, [A-Z][a-z]+)*(?:,? or [A-Z][a-z]+)? \d+ \+ Con\. modifier ?)+)",
        "the Fixed Hit Points by Class table",
    )
    per_class: dict[str, int] = {}
    for names, value in re.findall(r"([A-Z][a-z]+(?:, [A-Z][a-z]+)*(?:,? or [A-Z][a-z]+)?) (\d+) \+ Con\. modifier", fixed.group(1)):
        for name in re.split(r",\s*(?:or\s+)?|\s+or\s+", names):
            if name.strip():
                per_class[name.strip()] = int(value)
    find(creation, r"add the total \(minimum of (\d+)\) to your Hit Point maximum\. Instead of rolling, you can use the fixed value", "the level-up hit points")
    minimum = int(re.search(r"add the total \(minimum of (\d+)\) to your Hit Point maximum", creation).group(1))  # type: ignore[union-attr]
    advancement = find(creation, r"Character Advancement Level Experience Points Proficiency Bonus ((?:\d+ [\d,]+ \+\d+ ?)+)", "the Character Advancement table")
    levels = [int(level) for level, _, _ in re.findall(r"(\d+) ([\d,]+) (\+\d+)", advancement.group(1))]
    glossary, conditions_page = page("content24/appendices/rules-glossary.yml"), page("content24/chapter-1/conditions.yml")
    short = find(
        glossary,
        r"Short Rest rule \w+ rule A Short Rest is a (\d+)-hour period.*?To start a Short Rest, you must have at least (\d+) Hit Point\..*?"
        r"For each Hit Point Die you spend in this way, roll the die and add your (\w+) modifier to it\. You regain Hit Points equal to "
        r"the total \(minimum of (\d+) Hit Point\)",
        "the Short Rest",
    )
    long = find(
        glossary,
        r"Long Rest rule \w+ rule A Long Rest is a period of extended downtime—at least (\d+) hours.*?To start a Long Rest, you must have at "
        r"least (\d+) Hit Point\..*?You regain all lost Hit Points and all spent Hit Point Dice\..*?If you have the &Reference\[Exhaustion\] "
        r"condition, its level decreases by (\d+)\.",
        "the Long Rest",
    )
    listed = find(conditions_page, r"This glossary defines these conditions: (.*?) A condition doesn’t stack with itself", "the conditions").group(1)
    names = re.findall(r"@UUID\[[^\]]+\]\{(\w+)\}", listed)
    effects = condition_effects(glossary)
    if len(names) < 10:
        raise RulesTextError("the SRD's conditions no longer read as a list")
    exhaustion = find(
        glossary,
        r"Each time you receive it, you gain (\d+) Exhaustion level\. You die if your Exhaustion level is (\d+)\. D20 Tests Affected\. When "
        r"you make a &Reference\[D20 Test\], the roll is reduced by (\d+) times your Exhaustion level",
        "Exhaustion's levels",
    )
    dropping = find(
        damage_page,
        r"0 Hit Points and don’t die instantly, you have the &Reference\[(\w+)\] condition until you regain any Hit Points",
        "what 0 Hit Points does to a character",
    )
    heroic = find(
        glossary,
        r"If you \(a (player character)\) have (Heroic Inspiration), you can expend it to (reroll any die) immediately after rolling it, and "
        r"you must use the new roll\.\s*If you gain Heroic Inspiration but already have it, it’s lost unless you give it to a player "
        r"character who lacks it\.",
        "Heroic Inspiration",
    )
    attribution = find(legal, r"(This work includes material from the System Reference Document .*?legalcode) \.", "the attribution").group(1)

    return {
        "$comment": (
            "The fifth-edition SRD 5.2 pack, generated by tools/foundry-bridge/srd5e.py --pack from the SRD's own text in "
            "the open fifth-edition Foundry system's content24 journal; nothing is restated by hand. " + attribution.replace(" .", ".")
        ),
        "system": "srd-5e",
        "source": "System Reference Document 5.2",
        "license": "CC-BY-4.0",
        "test": {
            "kind": "d20-over",
            "die": 20,
            "modifier": "(score − 10) / 2, rounded down",
            "no_sheet_score": int(average.group(1)),
            # Advantage and Disadvantage: roll this many d20s and keep the higher or the lower.
            "advantage": {
                "dice": dice, "advantage": advantage.group(2), "disadvantage": advantage.group(3),
                # Both on one roll: neither, one d20, however many of each (They Don't Stack).
                **({"both": "neither"} if both else {}),
            },
            "cite": {
                "core_mechanic": "Playing the Game › D20 Tests",
                "modifier": "Playing the Game › Ability Scores and Modifiers",
                "no_sheet_score": "Playing the Game › Ability Scores (10–11: the human average)",
                "advantage": "Playing the Game › D20 Tests › Advantage and Disadvantage",
            },
        },
        "initiative": {
            "dice": "1d20",
            "characteristic": by_name[initiative.group(1)],
            "bonus": "modifier",
            "ties": [],
            "cite": "Playing the Game › Combat › Initiative",
        },
        "proficiency": {"by_level": by_level, "cite": "Playing the Game › D20 Tests › Proficiency"},
        "skill_ranks": {"by_rank": {"1": 1, "2": 2}, "names": ["proficient", "expertise"]},
        # The SRD leaves the DC to the GM; vtt's default when none is chosen is the table's middle row.
        "difficulties": {**difficulties, "default": "medium", "cite": "Playing the Game › D20 Tests › Typical Difficulty Classes"},
        "characteristics": abilities,
        "characteristics_cite": "Playing the Game › Ability Scores and Modifiers",
        # The SRD's humanoid stat blocks, for an NPC's sheet (rpg_builder's npc_sheet); the Commoner
        # is the SRD's ordinary person, used when no other block fits.
        "npcs": {"blocks": npc_stat_blocks(root, abilities), "generic": "commoner", "cite": "Monsters (actors24, every creature type)"},
        # What a character has that combat changes or reads: Hit Points and Armor Class, as resource
        # traits; without armour, AC is 10 plus the Dexterity modifier.
        "resources": [
            {"slug": "hit-points", "name": "Hit Points", "cite": "Rules Glossary › Hit Points"},
            {"slug": "armor-class", "name": "Armor Class", "cite": "Rules Glossary › Armor Class"},
            {"slug": "proficiency-bonus", "name": "Proficiency Bonus", "cite": "Playing the Game › D20 Tests › Proficiency"},
            # A character's level: its Proficiency Bonus and its Hit Point Dice (one per level) follow it.
            {"slug": "level", "name": "Level", "cite": "Creating a Character › Character Advancement"},
        ],
        "armor_class": {"base": int(base_ac.group(1)), "characteristic": by_name[base_ac.group(2)], "cite": "Creating a Character › Armor Class"},
        # Gaining a level: up to the Character Advancement table's last, each level after the first
        # adding the class's fixed hit points (the operator's choice over rolling) plus the
        # Constitution modifier, at least the minimum.
        "leveling": {
            "max_level": max(levels),
            "fixed_hit_points": per_class,
            "minimum_per_level": minimum,
            # Each class's Hit Point Die: a character has one per level, spent on a Short Rest.
            "hit_die": hit_dice(root),
            "cite": "Creating a Character › Gaining a Level; Fixed Hit Points by Class; Character Advancement",
        },
        # Resting (rpg_combat's rest): a Short Rest spends Hit Point Dice, each rolled plus the
        # Constitution modifier (at least the minimum); a Long Rest restores all Hit Points and Hit
        # Point Dice and takes one Exhaustion level off. Either needs at least the Hit Points to start.
        "rest": {
            "short": {
                "hours": int(short.group(1)),
                "needs_hit_points": int(short.group(2)),
                "hit_dice": {"characteristic": by_name[short.group(3)], "minimum": int(short.group(4))},
            },
            "long": {
                "hours": int(long.group(1)),
                "needs_hit_points": int(long.group(2)),
                "hit_points": "all",
                "hit_dice": "all",
                "exhaustion": -int(long.group(3)),
            },
            "cite": "Rules Glossary › Short Rest; Long Rest",
        },
        # The conditions a character can have (a condition doesn't stack, Exhaustion excepted: it has
        # levels, and its last is death); a character at 0 Hit Points has the one named until healed.
        "conditions": {
            "names": names,
            "levelled": {"Exhaustion": {"per": int(exhaustion.group(1)), "dies_at": int(exhaustion.group(2)), "d20_per_level": -int(exhaustion.group(3))}},
            "at_zero_hit_points": dropping.group(1),
            # What Prone and Grappled change in a fight (rpg_combat: attack rolls and moves).
            "effects": effects,
            "cite": "Playing the Game › Conditions; Rules Glossary › Exhaustion; Damage and Healing › Dropping to 0 Hit Points",
        },
        # Heroic Inspiration (rpg_dice: grant_inspiration, spend_inspiration): a player character holds
        # it or not; spent, it rerolls any one die just rolled, and the new roll stands. Gained while
        # held, it's lost unless given to a player character who lacks it.
        "inspiration": {
            "name": heroic.group(2),
            "max": 1,
            "who": "pc" if heroic.group(1) == "player character" else heroic.group(1),
            "spend": "reroll_die",
            "keep": "new",
            "gained_while_held": "lost unless given to a player character who lacks it",
            "cite": "Rules Glossary › Heroic Inspiration",
        },
        # Consumables that heal (use_item): their healing dice and whether a use spends one.
        "consumables": consumables(root),
        # What a built character starts carrying (rpg_builder: the wiki's give_item), option A.
        "starting_equipment": {**starting_equipment(root), "cite": "Creating a Character › Step 5; Character Classes; Character Origins"},
        # Generated loot at every location (rpg_dice roll_location_loot): homebrew, labelled so.
        "location_loot": location_loot(root),
        # A weapon attack: its ability by melee or range (Finesse: either), the same modifier on the
        # damage, a natural 20 a Critical Hit (the damage dice rolled twice), a natural 1 a miss.
        # A creature moves up to its Speed on its turn; the Dash gives it that much again; it can't end a
        # move in another creature's space. A sheet's or stat block's own Speed first; else the SRD's
        # worked example's (a Speed of 30 feet, 6 squares).
        "movement": {
            "default_speed": int(squares.group(1)),
            "dash": "speed",
            "end_in_occupied": False,
            "cite": "Combat › Movement and Position; Actions › Dash; Rule References › Moving Around Other Creatures",
        },
        "attack": {
            "melee": by_name[bonus.group(1)],
            "ranged": by_name[bonus.group(2)],
            "finesse": [by_name[finesse.group(1)], by_name[finesse.group(2)]],
            "damage_adds_modifier": True,
            "critical": {"natural": int(natural.group(1)), "dice": {"twice": 2}[twice.group(1)]},
            "miss": int(miss.group(1)),
            # Reach in feet; a Reach weapon's more; beyond normal range (to the long range) and a ranged
            # attack with an enemy this close both have Disadvantage. A single range is the limit.
            "reach": {
                "melee": int(reach.group(1)),
                "reach_property": int(longer.group(1)),
                "beyond_normal_range": "disadvantage",
                "close_combat": int(close.group(1)),
                "cite": "Rule References › Reach; Range; Ranged Attacks in Close Combat; Equipment › Weapon Properties › Reach",
            },
            "cite": "Creating a Character › Step 5; Equipment › Weapon Properties; Damage and Healing; D20 Tests › Rolling 20 or 1",
        },
        # The SRD's simple and martial weapons, for a character's attacks (rpg_combat) and what its
        # starting gold buys (rpg_builder).
        "weapons": weapons(root),
        # The SRD's armor and shield, with their prices (rpg_builder: what starting gold buys).
        "armor": armor(root),
        # The SRD's tools, each check's ability and its proficiency key (rpg_dice, rpg_builder).
        "tools": tools(root, abilities),
        # The Unarmed Strike any creature can make, beside whatever it carries (rpg_combat).
        "unarmed_strike": unarmed_strike(root),
        # The Improvised Weapon any creature can swing or throw: a stool, a bottle (rpg_combat; Zephyrex RPG, scen292).
        "improvised_weapon": improvised_weapon(root),
        # Creature sizes, smallest first (rpg_combat: a grapple or shove only on one at most a size larger).
        "sizes": {"order": sizes(root), "cite": "Rules Glossary › Creature Size; dnd5e config actorSizes"},
        # A caster's spell slots by level, and Pact Magic's (rpg_combat: levelled spells spend them).
        "spellcasting": spell_slots(root),
        # Character creation's three methods (Step 3), from the same text the module's rules step reads.
        "ability_methods": {**rules(root)["ability_methods"], "cite": "Creating a Character › Generate Your Scores"},
        # The creation steps a builder walks, with the trait kinds each chooses (the module's 5e kinds).
        "creation": {
            "steps": [
                {"step": int(number), "name": name, **({"choices": picks[name]} if name in picks else {})}
                for number, name in steps
            ],
            "cite": "Creating a Character",
        },
        "skills": skills,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--system", required=True, type=Path, help="The dnd5e Foundry system checkout")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pack", type=Path, help="Write vtt's srd-5e rules pack (rpg_systems/packs/srd-5e.json)")
    parser.add_argument("--rules", type=Path)
    args = parser.parse_args()
    if args.pack:
        pack = test_pack(args.system)
        text = json.dumps(pack, indent=2, ensure_ascii=False) + "\n"
        args.pack.write_text(text, encoding="utf-8")
        # And the copy the lite edition ships (@zephyrex/vtt-play's open packs), kept identical: a
        # server test fails if the two ever differ.
        lite = Path(__file__).resolve().parents[2] / "client" / "packages" / "vtt-play" / "packs" / args.pack.name
        if lite.parent.is_dir():
            lite.write_text(text, encoding="utf-8")
        print(json.dumps({"skills": len(pack["skills"]), "difficulties": pack["difficulties"]}, ensure_ascii=False))
        if not args.out:
            return 0
    if not args.out:
        parser.error("--out or --pack is required")
    bundle = extract(args.system)
    args.out.write_text(json.dumps(bundle) + "\n", encoding="utf-8")
    types: dict[str, int] = {}
    for document in bundle["documents"]:
        types[document["type"]] = types.get(document["type"], 0) + 1
    summary: dict[str, Any] = {"documents": len(bundle["documents"]), "problems": len(bundle["problems"]), "types": types}
    if args.rules:
        found = rules(args.system)
        args.rules.write_text(json.dumps(found) + "\n", encoding="utf-8")
        summary["rules"] = found["ability_methods"]
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
