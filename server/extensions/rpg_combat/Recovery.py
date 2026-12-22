# SPDX-License-Identifier: AGPL-3.0-or-later
"""A character's lasting state (CharacterStateModel): hit points that outlast a fight, rests, healing
and conditions, under the campaign's rules pack (Zephyrex RPG, 2026-11-28: "the story follows the
game's state"). The pack says what a rest does (``rest``), which conditions there are
(``conditions``), each class's Hit Point Die (``leveling.hit_die``) and what a healing consumable
heals (``consumables``); a system whose pack doesn't say has no rest and accepts any condition name.

A character with no state row is at its sheet's maximum, nothing spent, no condition. Every write is
the server's own (ROOT), made after the caller's GM check."""

from __future__ import annotations

import json
from typing import Any, Callable, Optional

from fastapi import HTTPException
from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager
from zephyrex.extensions.rpg_core.BLL_RPGCore import CampaignManager  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.BLL_RPGDice import DiceManager, live_draw  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.Dice import roll
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager  # type: ignore[import-not-found]
from zephyrex.lib.Environment import env

Draw = Callable[[int], int]


def _refuse(message: str) -> HTTPException:
    return HTTPException(status_code=422, detail={"message": message})


def _not_found(model: str) -> HTTPException:
    return HTTPException(status_code=404, detail={"message": f"Request searched {model} and could not find the required record."})




def _modifier(score: Optional[float]) -> int:
    """A d20 pack's ability modifier: (score − 10) / 2, rounded down; 0 without a score."""
    return 0 if score is None else (int(score) - 10) // 2


class Recovery:
    """One campaign's characters' lasting state, for a requester already known to be its GM (or the
    server)."""

    def __init__(self, model_registry: Any, campaign: Any, draw: Draw = live_draw) -> None:
        self.model_registry = model_registry
        self.campaign = campaign
        self.draw = draw
        self.dice = DiceManager.trusted(model_registry)
        system_id = self.dice.system_id_of(campaign)
        self.system_id = None if system_id is None else str(system_id)
        try:
            self.pack: dict[str, Any] = self.dice._pack_for(campaign)
        except HTTPException:
            self.pack = {}

    def _trusted(self, manager: type[Any]) -> Any:
        return manager.trusted(self.model_registry)

    # The record.

    def row(self, person_id: str) -> Any | None:
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CharacterStateManager

        found = self._trusted(CharacterStateManager).list(person_id=person_id)
        return found[0] if found else None

    def write(self, person_id: str, **values: Any) -> Any:
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CharacterStateManager

        states = self._trusted(CharacterStateManager)
        if "conditions" in values and isinstance(values["conditions"], list):
            values["conditions"] = json.dumps(values["conditions"]) if values["conditions"] else None
        row = self.row(person_id)
        if row is None:
            return states.create(person_id=person_id, **values)
        return states.update(id=row.id, **values)

    def sheet(self, person_id: str) -> tuple[dict[str, float], dict[str, float], list[str]]:
        """The character's characteristics and resources by slug, and its classes' names."""
        scores: dict[str, float] = {}
        resources: dict[str, float] = {}
        classes: list[str] = []
        values = self._trusted(PersonTraitManager).list(person_id=person_id) or []
        # The sheet's traits in one list, not a read each.
        traits = self.dice._by_id(TraitManager, (value.trait_id for value in values))
        for value in values:
            trait = traits.get(str(value.trait_id))
            if trait is None or not trait.slug:
                continue
            if self.system_id is not None and str(getattr(trait, "game_system_id", "") or "") not in ("", self.system_id):
                continue
            if trait.kind == "characteristic" and value.value is not None:
                scores[trait.slug] = float(value.value)
            elif trait.kind == "resource" and value.value is not None:
                resources[trait.slug] = float(value.value)
            elif trait.kind == "class" and trait.name:
                classes.append(str(trait.name))
        return scores, resources, classes

    def state(self, person_id: str) -> dict[str, Any]:
        """The character's state as character_sheet and the abilities report it: hit points now and
        their maximum, its Hit Point Dice (die, total, spent, left), Exhaustion and conditions."""
        row = self.row(person_id)
        scores, resources, classes = self.sheet(person_id)
        hp_max = None if resources.get("hit-points") is None else int(resources["hit-points"])
        hp = getattr(row, "hp", None)
        hit_die = next((int(die) for name, die in ((self.pack.get("leveling") or {}).get("hit_die") or {}).items() if name in classes), None)
        level = self.dice._level(person_id, self.campaign, True) if hit_die is not None else None
        total = int(level or 0) if hit_die is not None else 0
        spent = int(getattr(row, "hit_dice_spent", 0) or 0)
        return {
            "hp": hp_max if hp is None else int(hp),
            "hp_max": hp_max,
            "hit_dice": None if hit_die is None else {"die": f"d{hit_die}", "total": total, "spent": spent, "left": max(0, total - spent)},
            "exhaustion": int(getattr(row, "exhaustion", 0) or 0),
            "conditions": self.conditions(row),
        }

    @staticmethod
    def conditions(row: Any) -> list[str]:
        raw = getattr(row, "conditions", None)
        if not raw:
            return []
        try:
            found = json.loads(raw)
        except ValueError:
            return []
        return [str(one) for one in found] if isinstance(found, list) else []

    # Feature uses.

    def feature_uses(self, person_id: str) -> dict[str, dict[str, Any]]:
        """The character's limited features by slug (FeatureUses.py: {max, left, recovers}), from their
        module documents. A class's level is the character's own when it is their only class."""
        from zephyrex.extensions.rpg_combat.FeatureUses import Sheet, limited, spent_of
        from zephyrex.extensions.rpg_dice.D20 import proficiency_bonus  # type: ignore[import-not-found]
        from zephyrex.extensions.rpg_modules.BLL_RPGModules import ModuleRecordManager  # type: ignore[import-not-found]
        from zephyrex.logic.AbstractLogicManager.models import FieldComparison

        values = {str(one.trait_id): one.value for one in self._trusted(PersonTraitManager).list(person_id=person_id) if one.trait_id is not None}
        if not values:
            return {}
        traits = self._trusted(TraitManager)
        sheet = [
            one for one in traits.list(filters=[FieldComparison(traits.Model, "id", "in", sorted(values))]) or []
            if one.slug and (self.system_id is None or str(getattr(one, "game_system_id", "") or "") in ("", self.system_id))
        ]
        held = [one for one in sheet if one.kind in ("class", "class-feature", "species-trait", "feat")]
        if not held:
            return {}
        records = self._trusted(ModuleRecordManager)
        documents: dict[str, dict[str, Any]] = {}
        for record in records.list(filters=[FieldComparison(records.Model, "entity_id", "in", [one.id for one in held])], entity_type="trait") or []:
            documents.setdefault(str(record.entity_id), record.data or {})
        classes = [one for one in held if one.kind == "class"]
        level = self.dice._level(person_id, self.campaign, True)
        scores = {str(one.slug): float(values[str(one.id)]) for one in sheet if one.kind == "characteristic" and values[str(one.id)] is not None}
        bonus = next((values[str(one.id)] for one in sheet if one.kind == "resource" and one.slug == "proficiency-bonus"), None)
        if bonus is None and level is not None and self.pack.get("proficiency"):
            bonus = proficiency_bonus(self.pack, max(1, level))
        by_class = {
            str(documents.get(str(one.id), {}).get("identifier") or one.slug): (level if len(classes) == 1 else None, documents.get(str(one.id), {}))
            for one in classes
        }
        features = [(str(one.slug), documents[str(one.id)]) for one in held if one.kind != "class" and str(one.id) in documents]
        spent = spent_of(getattr(self.row(person_id), "features_spent", None))
        return limited(features, Sheet(scores, int(bonus or 0), by_class), spent)

    def use_feature(self, person_id: str, feature: str, count: int = 1) -> dict[str, Any]:
        """Spend ``count`` uses of a limited feature on the sheet, by slug; what it does is narrated."""
        from zephyrex.extensions.rpg_combat.FeatureUses import spent_of

        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            raise _refuse("count is a whole number from 1")
        uses = self.feature_uses(person_id).get(feature)
        if uses is None:
            raise _refuse(f"{feature!r} isn't a feature of theirs with limited uses (person_actions lists them)")
        if count > uses["left"]:
            raise _refuse(f"Only {uses['left']} of {uses['max']} uses left")
        spent = spent_of(getattr(self.row(person_id), "features_spent", None))
        spent[feature] = spent.get(feature, 0) + count
        self.write(person_id, features_spent=json.dumps(spent))
        return {"person_id": person_id, "feature": feature, "used": count, "uses": {**uses, "left": uses["left"] - count}}

    def _rest_features(self, person_id: str, kind: str) -> None:
        """The feature uses a rest of ``kind`` gives back."""
        from zephyrex.extensions.rpg_combat.FeatureUses import after_rest, spent_of

        spent = spent_of(getattr(self.row(person_id), "features_spent", None))
        if spent:
            self.write(person_id, features_spent=json.dumps(after_rest(spent, self.feature_uses(person_id), kind)))

    # Hit points.

    def set_hp(self, person_id: str, hp: int) -> dict[str, Any]:
        """Hit points now (a hit in a fight, a heal): kept between 0 and the maximum; at 0 a character
        gains the pack's at-zero condition (Unconscious), and regaining any ends it."""
        state = self.state(person_id)
        hp_max = state["hp_max"]
        hp = max(0, hp if hp_max is None else min(hp, hp_max))
        conditions = list(state["conditions"])
        at_zero = (self.pack.get("conditions") or {}).get("at_zero_hit_points")
        person = self._trusted(PersonManager).get(id=person_id)
        if at_zero and getattr(person, "kind", None) == "pc":
            if hp == 0 and at_zero not in conditions:
                conditions.append(at_zero)
            elif hp > 0 and state["hp"] == 0 and at_zero in conditions:
                conditions.remove(at_zero)
        self.write(person_id, hp=hp, conditions=conditions)
        self._sync_fights(person_id, hp)
        return self.state(person_id)

    def _sync_fights(self, person_id: str, hp: int) -> None:
        """A heal mid-fight shows in the fight: the character's combatant in a running encounter."""
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CombatantManager, EncounterManager

        encounters = self._trusted(EncounterManager)
        combatants = self._trusted(CombatantManager)
        for one in combatants.list(person_id=person_id):
            try:
                encounter = encounters.get(id=one.encounter_id)
            except HTTPException:
                continue
            if encounter.status != "ended" and one.hp_max is not None:
                combatants.update_trusted(id=one.id, hp=hp, is_defeated=hp == 0)

    def heal(self, person_id: str, formula: str) -> dict[str, Any]:
        rolled = roll(formula, self.draw)
        before = self.state(person_id)
        after = self.set_hp(person_id, int(before["hp"] or 0) + int(rolled.total))
        return {"formula": formula, "rolled": int(rolled.total), "hp_before": before["hp"], **after}

    # Rest.

    def _fighting(self) -> bool:
        from zephyrex.extensions.rpg_combat.BLL_RPGCombat import EncounterManager

        return any(one.status == "running" for one in self._trusted(EncounterManager).list(campaign_id=self.campaign.id))

    def rest(self, person_id: str, kind: str, hit_dice: Optional[int] = None) -> dict[str, Any]:
        """One character's rest of ``kind`` (the pack's: short or long), as the pack's rest rules say.
        A Short Rest spends Hit Point Dice, each rolled plus the Constitution modifier (at least the
        minimum), one at a time until the character is whole or the dice (or ``hit_dice``, at most)
        run out; a Long Rest restores all hit points and Hit Point Dice and takes Exhaustion levels
        off. A character below the hit points a rest needs to start gets none of it (``refused``)."""
        rules = (self.pack.get("rest") or {}).get(kind)
        before = self.state(person_id)
        person = self._trusted(PersonManager).get(id=person_id)
        out: dict[str, Any] = {"person_id": person_id, "name": getattr(person, "name", None), "hp_before": before["hp"]}
        needs = int(rules.get("needs_hit_points") or 0) if rules else 0
        if before["hp"] is not None and before["hp"] < needs:
            return {**out, **before, "refused": f"A {kind} rest needs at least {needs} Hit Point{'s' if needs != 1 else ''} to start"}
        conditions = list(before["conditions"])
        self._rest_features(person_id, kind)
        if kind == "long":
            exhaustion = max(0, before["exhaustion"] + int(rules.get("exhaustion") or 0))
            if exhaustion == 0 and "Exhaustion" in conditions:
                conditions.remove("Exhaustion")
            # And every spell slot back (Pact Magic's too): a Long Rest restores them.
            self.write(person_id, hp=before["hp_max"], hit_dice_spent=0, exhaustion=exhaustion, conditions=conditions, slots_spent="{}", pact_spent=0)
            if before["hp_max"] is not None:
                self._sync_fights(person_id, int(before["hp_max"]))
            return {**out, **self.state(person_id), "rolls": []}
        # Pact Magic's slots come back on a Short Rest (the pack's pact_recovers_on).
        if ((self.pack.get("spellcasting") or {}).get("pact_recovers_on")) == kind:
            self.write(person_id, pact_spent=0)
        dice = before["hit_dice"]
        rolls: list[dict[str, Any]] = []
        hp = before["hp"]
        if dice is not None and hp is not None and before["hp_max"] is not None:
            scores, _, _ = self.sheet(person_id)
            spend = rules.get("hit_dice") or {}
            bonus = _modifier(scores.get(str(spend.get("characteristic") or "constitution")))
            least = int(spend.get("minimum") or 1)
            sides = int(dice["die"][1:])
            budget = dice["left"] if hit_dice is None else min(dice["left"], max(0, int(hit_dice)))
            while budget > 0 and hp < before["hp_max"]:
                face = int(self.draw(sides))
                gained = max(least, face + bonus)
                hp = min(before["hp_max"], hp + gained)
                rolls.append({"die": dice["die"], "roll": face, "modifier": bonus, "regained": gained})
                budget -= 1
            if rolls:
                self.write(person_id, hit_dice_spent=dice["spent"] + len(rolls))
                self.set_hp(person_id, hp)
        return {**out, **self.state(person_id), "rolls": rolls}

    def rest_all(self, person_ids: list[str], kind: str, hit_dice: Optional[int] = None) -> dict[str, Any]:
        kinds = [one for one in (self.pack.get("rest") or {}) if one != "cite"]
        if not kinds:
            raise _refuse(f"{self.pack.get('system') or 'This system'}'s rules pack has no rest rules")
        if kind not in kinds:
            raise _refuse(f"A rest is {' or '.join(kinds)}, not {kind!r}")
        if self._fighting():
            raise _refuse("Rolling Initiative interrupts a rest: end the fight first")
        return {"kind": kind, "rested": [self.rest(person_id, kind, hit_dice) for person_id in person_ids]}

    # Conditions.

    def set_condition(self, person_id: str, condition: str, present: bool = True) -> dict[str, Any]:
        """Give a character a condition, or take one off. The pack's conditions only, where it lists
        them (by name, any case); a levelled condition (Exhaustion) goes up or down a level instead,
        and ends at 0; ``dies`` says when its last level is reached."""
        table = self.pack.get("conditions") or {}
        names = list(table.get("names") or [])
        name = next((one for one in names if one.casefold() == condition.strip().casefold()), None) if names else condition.strip()
        if not name:
            raise _refuse(f"{condition!r} isn't a condition here: {', '.join(names)}" if names else "Name the condition")
        state = self.state(person_id)
        conditions = list(state["conditions"])
        levelled = (table.get("levelled") or {}).get(name)
        dies = False
        if levelled is not None:
            level = max(0, state["exhaustion"] + (int(levelled.get("per") or 1) * (1 if present else -1)))
            dies = level >= int(levelled.get("dies_at") or 10**6)
            if level > 0 and name not in conditions:
                conditions.append(name)
            if level == 0 and name in conditions:
                conditions.remove(name)
            self.write(person_id, exhaustion=level, conditions=conditions)
        else:
            if present and name not in conditions:
                conditions.append(name)
            if not present and name in conditions:
                conditions.remove(name)
            self.write(person_id, conditions=conditions)
        return {"person_id": person_id, "condition": name, "present": name in self.state(person_id)["conditions"], "dies": dies, **self.state(person_id)}

    # Items.

    def consumable(self, item: Any) -> Optional[dict[str, Any]]:
        """The pack's consumable an item is: by its compendium source, else by its name's slug."""
        source = str(getattr(item, "compendium_source", "") or "")
        name = str(getattr(item, "name", "") or "")
        slug = "-".join("".join(ch if ch.isalnum() else " " for ch in name.lower()).split())
        for one in self.pack.get("consumables") or []:
            if source and source in (one.get("uuids") or []):
                return dict(one)
        return next((dict(one) for one in self.pack.get("consumables") or [] if one.get("slug") == slug), None)


    def use_item(self, person_id: str, item_instance_id: str, quantity: int = 1) -> dict[str, Any]:
        """A character uses ``quantity`` of something they carry. A consumable the pack knows (a
        Potion of Healing) does what the pack says, once per unit (its healing rolled and added,
        up to the maximum), and a use spends it; another consumable is spent with no rules effect;
        anything else has no use the rules know, and is refused (narrate it, or test_options). The
        carrying and spending are the wiki's (items_carried, spend_item)."""
        from zephyrex.extensions.rpg_scene.WikiItems import carried_by, wiki_items  # type: ignore[import-not-found]

        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
            raise _refuse("quantity is a whole number from 1")
        carried = carried_by(self.model_registry, env("SYSTEM_ID"), person_id)
        if carried is None:
            raise _refuse("The wiki offers no items_carried: nothing can be used")
        held = next((one for one in carried if str(one.get("item_instance_id")) == str(item_instance_id)), None)
        if held is None:
            raise HTTPException(status_code=409, detail={"message": "They don't carry that"})
        if quantity > int(held.get("quantity") or 1):
            raise _refuse(f"They carry only {int(held.get('quantity') or 1)}")
        item = None
        if held.get("item_id"):
            try:
                from zephyrex.extensions.world_inventory.BLL_WorldInventory import ItemManager  # type: ignore[import-not-found]

                item = self._trusted(ItemManager).get(id=held["item_id"])
            except (ImportError, HTTPException):
                item = None
        name = str(held.get("name") or getattr(item, "name", "") or "Something")
        effect = None if item is None else self.consumable(item)
        consumable = effect is not None or str(held.get("kind") or getattr(item, "kind", "") or "") == "consumable"
        if not consumable:
            raise _refuse(f"{name} has no use the rules know: narrate it, or test it (test_options)")
        healing = [self.heal(person_id, str(effect["healing"])) for _ in range(quantity)] if effect and effect.get("healing") else []
        spent: dict[str, Any] = {}
        if effect is None or effect.get("spent_on_use", True):
            spent = wiki_items(self.model_registry, "spend_item", env("SYSTEM_ID"), person_id=person_id, item_instance_id=str(item_instance_id), quantity=quantity) or {}
        state = self.state(person_id)
        return {
            "person_id": person_id,
            "item_instance_id": str(item_instance_id),
            "name": name,
            "used": quantity,
            "effect": None if not healing else {"healing": effect["healing"] if effect else None, "rolled": [one["rolled"] for one in healing]},
            "spent": int(spent.get("spent") or 0),
            "left": int(spent["left"]) if "left" in spent else int(held.get("quantity") or 1),
            **state,
        }


def hit_points_and_conditions(model_registry: Any, system_of: dict[str, Optional[str]]) -> dict[str, dict[str, Any]]:
    """Several characters' {hp, hp_max, conditions}, each as Recovery.state has them, in three lists
    however many they are. ``system_of``: each person's campaign's game system id. The caller has
    checked who may read them."""
    from zephyrex.extensions.rpg_combat.BLL_RPGCombat import CharacterStateManager
    from zephyrex.logic.AbstractLogicManager.models import FieldComparison

    if not system_of:
        return {}

    def of_people(manager: Any) -> list[Any]:
        return manager.list(filters=[FieldComparison(manager.Model, "person_id", "in", sorted(system_of))]) or []

    values = [one for one in of_people(PersonTraitManager.trusted(model_registry)) if one.trait_id is not None and one.value is not None]
    traits = TraitManager.trusted(model_registry)
    ids = sorted({str(one.trait_id) for one in values})
    named = traits.list(filters=[FieldComparison(traits.Model, "id", "in", ids)], kind="resource", slug="hit-points") if ids else []
    # Each hit-points trait's game system ("" for none: any campaign's).
    system_by_trait = {str(one.id): str(getattr(one, "game_system_id", "") or "") for one in named or [] if getattr(one, "deleted_at", None) is None}
    most: dict[str, int] = {}
    for one in values:
        person_id, trait_id = str(one.person_id), str(one.trait_id)
        system_id = system_of[person_id]
        if trait_id in system_by_trait and (system_id is None or system_by_trait[trait_id] in ("", str(system_id))):
            most[person_id] = int(one.value)
    rows: dict[str, Any] = {}
    for row in of_people(CharacterStateManager.trusted(model_registry)):
        rows.setdefault(str(row.person_id), row)
    found: dict[str, dict[str, Any]] = {}
    for person_id in system_of:
        row, hp_max = rows.get(person_id), most.get(person_id)
        hp = getattr(row, "hp", None)
        found[person_id] = {"hp": hp_max if hp is None else int(hp), "hp_max": hp_max, "conditions": Recovery.conditions(row)}
    return found


def recovery_for(model_registry: Any, requester_id: str, campaign_id: str, draw: Draw = live_draw) -> Recovery:
    """The campaign's Recovery, for its GM (or the server); anyone else a 404."""
    try:
        campaign = CampaignManager.trusted(model_registry).get(id=campaign_id)
    except HTTPException as error:
        raise _not_found("CampaignModel") from error
    owners = {str(one) for one in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if one}
    if getattr(campaign, "deleted_at", None) is not None or (
        str(requester_id) not in owners and str(requester_id) not in {str(env("ROOT_ID")), str(env("SYSTEM_ID"))}
    ):
        raise _not_found("CampaignModel")
    return Recovery(model_registry, campaign, draw)


def campaign_of_person(model_registry: Any, person_id: str) -> str:
    try:
        person = PersonManager.trusted(model_registry).get(id=person_id)
    except HTTPException as error:
        raise _not_found("PersonModel") from error
    if getattr(person, "deleted_at", None) is not None or not getattr(person, "campaign_id", None):
        raise _not_found("PersonModel")
    return str(person.campaign_id)
