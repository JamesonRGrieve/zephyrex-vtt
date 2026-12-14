# SPDX-License-Identifier: AGPL-3.0-or-later
"""A setting pregen's starting sheet by the fifth-edition SRD's creation rules (rpg_builder's
build_pregen). Pure: it reads the pregen's own line ("Level 1 Dragonborn Cleric, Acolyte background
(SRD 5.2.1)") and the srd5e module's documents (each class, background and species with its Foundry
system data), and returns what the rules fix: the three origins, the standard array as the SRD's
Standard Array by Class places it, the saving throws and skills granted outright, the features each
grants at that level, and the hit points. Every choice the rules leave to the player and the pregen's
data doesn't settle (a skill pick, the background's ability increase, the starting-equipment option, a
size, a feat) is a gap, reported and left open: nothing is guessed (operator, 2026-11-22).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Optional

from zephyrex.extensions.rpg_builder.Kits import KitError, has_gold, option_named
from zephyrex.extensions.rpg_builder.Kits import buy as buy_with

# The SRD editions the srd5e module's documents follow (its 2024 packs).
EDITIONS = ("5.2", "5.2.1")
# A pregen's first line: its level, species, class and background, and the SRD it follows.
LINE = re.compile(r"Level (\d+) (.+?), (.+?) background \(SRD ([\d.]+)\)", re.IGNORECASE)
# A caster's spells, after their line (Zephyrex VTT, 2026-12-04: Corin's "casts fire bolt" had no spell):
# "Cantrips: Fire Bolt, Mage Hand, Light. Prepared: Magic Missile, Shield, Sleep."
SPELL_LINES = re.compile(r"\b(Cantrips|Prepared)\s*:\s*([^.\n]+)", re.IGNORECASE)
# A pregen's own loadout, when its note states one (Zephyrex RPG's run101, 2026-12-05: Brakka's
# warhammer was in her story, not her kit): "Equipment: Chain Mail, Warhammer, Handaxe ×2, 10 GP."
# It replaces the class's and background's option A; each item is still matched by its name.
EQUIPMENT_LINE = re.compile(r"\bEquipment\s*:\s*([^.\n]+)", re.IGNORECASE)
_COUNTED = re.compile(r"^(?:(\d+)\s+(.+?)|(.+?)\s*[×x]\s*(\d+))$")
_COINS = re.compile(r"^(\d+)\s*(cp|sp|ep|gp|pp)$", re.IGNORECASE)


@dataclass(frozen=True)
class Document:
    """One module document: the trait it became and the record's source data."""

    trait_id: str
    source_id: str
    name: str
    data: Mapping[str, Any]


@dataclass
class Gap:
    what: str
    detail: str


@dataclass
class PregenLine:
    level: int
    species: str
    klass: str
    background: str
    edition: str


@dataclass
class Plan:
    """What the rules fix, and what they leave open."""

    line: Optional[PregenLine] = None
    origins: dict[str, str] = field(default_factory=dict)  # kind → trait_id
    features: list[str] = field(default_factory=list)  # source ids of granted features and spells
    abilities: dict[str, int] = field(default_factory=dict)  # characteristic slug → score
    saves: list[str] = field(default_factory=list)  # characteristic slugs
    skills: list[str] = field(default_factory=list)  # skill slugs, proficient
    tools: list[str] = field(default_factory=list)  # tool slugs, proficient (the pack's tools, by the grant's key)
    hp: Optional[int] = None
    gaps: list[Gap] = field(default_factory=list)
    # What the character starts carrying: the class's and background's option A (the pack's
    # starting_equipment), by item name with its count, and its coins by currency.
    equipment: list[tuple[str, int]] = field(default_factory=list)
    coins: dict[str, int] = field(default_factory=dict)

    level: int = 1
    # The species is one of several lineages the module holds ("Gnome": Forest or Rock), the
    # player's choice: the rest builds, the lineage is an open choice.
    lineage_open: bool = False

    @property
    def buildable(self) -> bool:
        species_settled = self.line is not None and (is_unknown(self.line.species) or self.lineage_open)
        needed = {"class", "background"} | (set() if species_settled else {"species"})
        return self.line is not None and needed <= set(self.origins) and bool(self.abilities)


def is_unknown(species: str) -> bool:
    """A pregen whose species is canonically unknown ("Level 1 Unknown Bard"): built with no species
    traits rather than refused (operator, 2026-11-23)."""
    return species.strip().casefold() == "unknown"


def name_key(name: str) -> str:
    """A name as compared: "Elf, High" and "High Elf" are one species."""
    first, _, rest = name.partition(",")
    words = f"{rest} {first}" if rest else first
    return " ".join(re.findall(r"[a-z]+", words.lower()))


def spoken(name: str) -> str:
    """A name as said: "Gnome, Forest" is "Forest Gnome"."""
    first, _, rest = name.partition(",")
    return f"{rest.strip()} {first.strip()}" if rest.strip() else name.strip()


def lineages_of(species: Mapping[str, Document], name: str) -> list[Document]:
    """The module's lineages of a species named alone: "Gnome" is "Gnome, Forest" and "Gnome, Rock"
    (their keys end with the species' own), in name order."""
    key = name_key(name)
    found = [document for found_key, document in species.items() if found_key != key and found_key.endswith(f" {key}")]
    return sorted(found, key=lambda one: one.name)


def parse_line(text: str, classes: Sequence[str]) -> Optional[PregenLine]:
    """The pregen's line, with species and class split on the module's class names."""
    found = LINE.search(text or "")
    if found is None:
        return None
    level, who, background, edition = found.groups()
    for klass in sorted(classes, key=len, reverse=True):
        match = re.fullmatch(rf"(.+?) {re.escape(klass)}", who.strip(), re.IGNORECASE)
        if match:
            return PregenLine(int(level), match.group(1).strip(), klass, background.strip(), edition)
    return PregenLine(int(level), who.strip(), "", background.strip(), edition)


def _modifier(score: int) -> int:
    return (score - 10) // 2


def advancements_of(system: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """A document's advancements, whichever form its module stored them in: a list, or (newer
    dnd5e data) an object keyed by each advancement's id, whose keys alone would read as strings.
    Anything that isn't an advancement is skipped."""
    raw = system.get("advancement") or []
    if isinstance(raw, Mapping):
        values: list[Any] = list(raw.values())
    elif isinstance(raw, (list, tuple)):
        values = list(raw)
    else:
        values = []
    return [one for one in values if isinstance(one, Mapping)]


def _at(advancement: Mapping[str, Any], level: int) -> bool:
    """Whether an advancement applies by this level (an origin's have level 0 or none)."""
    at = advancement.get("level")
    return at is None or int(at) <= level


def spell_names(text: str) -> list[str]:
    """The spells a pregen's note names on its Cantrips: and Prepared: lines, in order, once each."""
    found: list[str] = []
    for _, names in SPELL_LINES.findall(text or ""):
        for name in names.split(","):
            name = name.strip()
            if name and name.casefold() not in {one.casefold() for one in found}:
                found.append(name)
    return found


def stated_equipment(text: str) -> Optional[tuple[list[tuple[str, int]], dict[str, int]]]:
    """The loadout a pregen's note states on its Equipment: line, as (items by name with their count,
    coins by currency); None when the note states none. "Handaxe ×2", "Handaxe x2" and "2 Handaxe"
    count two; "10 GP" is coins."""
    found = EQUIPMENT_LINE.search(text or "")
    if found is None:
        return None
    items: dict[str, tuple[str, int]] = {}
    coins: dict[str, int] = {}
    for part in found.group(1).split(","):
        part = part.strip()
        if not part:
            continue
        coin = _COINS.match(part)
        if coin:
            coins[coin.group(2).lower()] = coins.get(coin.group(2).lower(), 0) + int(coin.group(1))
            continue
        counted = _COUNTED.match(part)
        name, count = (part, 1) if counted is None else ((counted.group(2), int(counted.group(1))) if counted.group(1) else (counted.group(3), int(counted.group(4))))
        key = name.strip().casefold()
        held = items.get(key)
        items[key] = (held[0], held[1] + count) if held else (name.strip(), count)
    return list(items.values()), coins


def plan(
    line: Optional[PregenLine],
    catalog: Mapping[str, Mapping[str, Document]],
    pack: Mapping[str, Any],
    level: Optional[int] = None,
    text: str = "",
    scores: Optional[Mapping[str, int]] = None,
    kits: Optional[Mapping[str, str]] = None,
    buy: Sequence[str] = (),
) -> Plan:
    """The pregen's sheet: ``catalog`` is kind (class, background, species) → name_key → document.
    ``level`` advances the level-1 base build to that level (a campaign's starting level); none
    keeps the line's own. ``scores`` are ability scores the character already has (a player's,
    rolled or bought): they stand in place of the standard array, and the hit points follow them.
    ``kits`` are the starting-equipment options chosen ({"class": "B"}: Kits.py), the rest option A;
    ``buy`` what a gold option's coins buy, in turn. Either one sets aside a note's Equipment: line.
    A choice the kit hasn't, or a purchase the rules don't allow, raises Kits.KitError."""
    result = Plan(line=line)
    kits = dict(kits or {})
    stated = stated_equipment(text) if not kits and not buy else None
    if line is None:
        result.gaps.append(Gap("line", "No 'Level N <species> <class>, <background> background (SRD x)' line to build from"))
        return result
    if line.edition not in EDITIONS:
        result.gaps.append(Gap("edition", f"SRD {line.edition}: the srd5e module carries SRD 5.2.1 only"))
        return result
    if line.level != 1:
        result.gaps.append(Gap("level", f"Level {line.level}: a pregen's line is its level-1 base build"))
        return result
    target = level if level is not None else 1
    leveling = pack.get("leveling") or {}
    top = int(leveling.get("max_level") or 1)
    if not 1 <= target <= top:
        result.gaps.append(Gap("level", f"Level {target}: this system's characters go from level 1 to {top}"))
        return result
    result.level = target

    chosen: dict[str, Document] = {}
    for kind, name in (("class", line.klass), ("background", line.background), ("species", line.species)):
        if kind == "species" and is_unknown(name):
            continue
        document = catalog.get(kind, {}).get(name_key(name)) if name else None
        if document is None and kind == "species" and name:
            lineages = lineages_of(catalog.get("species", {}), name)
            if len(lineages) == 1:
                document = lineages[0]
            elif lineages:
                # The SRD's lineages are the player's choice (a Forest or a Rock Gnome): never guessed.
                result.lineage_open = True
                result.gaps.append(Gap("species", f"{name}: choose a lineage: {' or '.join(spoken(one.name) for one in lineages)}"))
                continue
        if document is None:
            result.gaps.append(Gap(kind, f"No {kind} called {name or '(none)'!r} in the srd5e module"))
        else:
            chosen[kind] = document
            result.origins[kind] = document.trait_id

    abilities = {one["short"].lower(): one["slug"] for one in pack["characteristics"]}
    skills = {one["key"]: one["slug"] for one in pack["skills"] if one.get("key")}
    tools = {one["key"]: one["slug"] for one in pack.get("tools") or [] if one.get("key")}
    klass = chosen.get("class")
    if scores:
        result.abilities = {slug: int(score) for slug, score in scores.items()}
    elif klass is not None:
        placed = (pack.get("ability_methods", {}).get("standard_array_by_class") or {}).get(klass.source_id)
        if placed is None:
            result.gaps.append(Gap("abilities", f"The SRD's Standard Array by Class has no row for {klass.name}"))
        else:
            result.abilities = {slug: int(score) for slug, score in placed["scores"].items()}

    for kind, document in chosen.items():
        system = document.data or {}
        for advancement in advancements_of(system):
            if not _at(advancement, target):
                continue
            kind_of = advancement.get("type")
            title = advancement.get("title") or kind_of
            config = advancement.get("configuration") or {}
            if kind_of == "Trait":
                # A class's second set (classRestriction: secondary) is for multiclassing only.
                if advancement.get("classRestriction") == "secondary":
                    continue
                for grant in config.get("grants") or []:
                    family, _, key = grant.partition(":")
                    if family == "skills" and key in skills:
                        result.skills.append(skills[key])
                    elif family == "saves" and key in abilities:
                        result.saves.append(abilities[key])
                    elif family == "tool" and key.rsplit(":", 1)[-1] in tools:
                        # tool:thief, tool:art:calligrapher: the last part is the tool's own key.
                        result.tools.append(tools[key.rsplit(":", 1)[-1]])
                for choice in config.get("choices") or []:
                    pool = ", ".join(choice.get("pool") or [])
                    result.gaps.append(Gap(kind, f"{document.name} › {title}: choose {choice.get('count')} of {pool}"))
            elif kind_of == "ItemGrant":
                if config.get("optional"):
                    result.gaps.append(Gap(kind, f"{document.name} › {title}: optional grants"))
                for item in config.get("items") or []:
                    if not item.get("optional") and item.get("uuid"):
                        result.features.append(item["uuid"])
            elif kind_of == "ItemChoice":
                counts = config.get("choices") or {}
                if any(int(at) <= target and (one or {}).get("count") for at, one in counts.items()):
                    result.gaps.append(Gap(kind, f"{document.name} › {title}: choose from its options"))
            elif kind_of == "AbilityScoreImprovement":
                points = config.get("points") or 0
                if points:
                    allowed = [abilities.get(key, key) for key in ("str", "dex", "con", "int", "wis", "cha") if key not in (config.get("locked") or [])]
                    result.gaps.append(
                        Gap(kind, f"{document.name} › {title}: {points} points among {', '.join(allowed)}, at most +{config.get('cap', points)} each")
                    )
            elif kind_of == "Size":
                sizes = config.get("sizes") or []
                if len(sizes) > 1:
                    result.gaps.append(Gap(kind, f"{document.name} › size: one of {', '.join(sizes)}"))
            elif kind_of == "Subclass" and advancement.get("level") is not None:
                result.gaps.append(Gap(kind, f"{document.name} › {title}: choose a subclass"))
        casting = (system.get("spellcasting") or {}).get("progression")
        if kind == "class" and casting and casting != "none":
            named = spell_names(text)
            for name in named:
                spell = catalog.get("spell", {}).get(name_key(name))
                if spell is None:
                    result.gaps.append(Gap("spells", f"No spell called {name!r} in the srd5e module"))
                elif spell.source_id not in result.features:
                    result.features.append(spell.source_id)
            if not named:
                # Their slots follow from the class and level (rpg_combat, the pack's tables); the spells are chosen.
                result.gaps.append(Gap("spells", f"{document.name}'s spells known and prepared: chosen by the player"))
        if kind in ("class", "background") and stated is None:
            kit = ((pack.get("starting_equipment") or {}).get(f"{kind}es" if kind == "class" else f"{kind}s") or {}).get(document.name)
            if kit is None:
                if system.get("startingEquipment"):
                    result.gaps.append(Gap("equipment", f"{document.name}'s starting equipment: not in the rules pack, choose it"))
            else:
                # Option A, as fixed hit points over rolling, unless the player chose: what they could
                # take instead stays open only when nobody chose.
                picked = option_named(kit, kits[kind], document.name) if kind in kits else kit
                result.equipment.extend((str(one["name"]), int(one["count"])) for one in picked.get("items") or [])
                for currency, count in (picked.get("coins") or {}).items():
                    result.coins[currency] = result.coins.get(currency, 0) + int(count)
                for choice in picked.get("choices") or []:
                    result.gaps.append(Gap("equipment", f"{document.name}'s starting equipment: choose {choice}"))
                if kind not in kits and kit.get("passed_over"):
                    result.gaps.append(
                        Gap("equipment", f"{document.name}'s starting equipment: option A given; instead, {' or '.join(kit['passed_over'])}")
                    )

    if stated is not None:
        # The note's own loadout in place of option A: nothing chosen for the player, nothing left open.
        result.equipment, result.coins = stated
    elif buy:
        names = {kind: document.name for kind, document in chosen.items() if kind in ("class", "background")}
        if "class" not in names or not has_gold(pack, kits, names):
            raise KitError("Nothing to buy with: no starting-equipment option chosen is gold")
        bought, result.coins = buy_with(pack, names["class"], result.coins, buy)
        result.equipment.extend(bought)
    result.saves = list(dict.fromkeys(result.saves))
    result.skills = list(dict.fromkeys(result.skills))
    result.tools = list(dict.fromkeys(result.tools))
    result.features = list(dict.fromkeys(result.features))
    if klass is not None and result.abilities:
        die = str(((klass.data or {}).get("hd") or {}).get("denomination") or "")
        if "constitution" not in result.abilities:
            result.gaps.append(Gap("hp", "No Constitution score: the hit points are open"))
        elif die.startswith("d") and die[1:].isdigit():
            con = _modifier(result.abilities["constitution"])
            result.hp = int(die[1:]) + con
            if target > 1:
                fixed = (leveling.get("fixed_hit_points") or {}).get(klass.name)
                if fixed is None:
                    result.gaps.append(Gap("hp", f"No fixed hit points for {klass.name} in the pack: levels 2 to {target} are open"))
                else:
                    # Each level after the first: the class's fixed value + Con, at least the minimum.
                    result.hp += (target - 1) * max(int(leveling.get("minimum_per_level", 1)), int(fixed) + con)
    return result
