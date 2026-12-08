"""A stat block's Multiattack read from its own text (the srd-5e pack's blocks, as srd5e.py resolves
them from dnd5e 6.0.6's actors24)."""

from __future__ import annotations

from zephyrex.extensions.rpg_combat.Multiattack import Plan, Strikes, plan_of, sequence, summary


def test_a_number_of_one_attack() -> None:
    assert plan_of("The animated armor makes two Slam attacks.", "Animated Armor") == Plan((Strikes(2, ("Slam",)),))


def test_attacks_in_any_combination_take_any_of_those_named() -> None:
    plan = plan_of("The bandit captain makes two attacks, using Scimitar and Pistol in any combination.", "Bandit Captain")
    assert plan == Plan((Strikes(2, ("Scimitar", "Pistol")),))
    assert sequence(plan, ["Scimitar", "Pistol", "Unarmed Strike"]) == ["Scimitar", "Scimitar"]
    assert sequence(plan, ["Pistol"]) == ["Pistol", "Pistol"], "the one it holds"
    three = plan_of("The assassin makes three attacks, using Shortsword or Light Crossbow in any combination.", "Assassin")
    assert three is not None and three.strikes == (Strikes(3, ("Shortsword", "Light Crossbow")),)


def test_several_kinds_in_order_and_only_the_first_way() -> None:
    devil = plan_of("The barbed devil makes one Claws attack and one Tail attack, or it makes two Hurl Flame attacks.", "Barbed Devil")
    assert devil == Plan((Strikes(1, ("Claws",)), Strikes(1, ("Tail",))))
    assert sequence(devil, ["Claws", "Tail"]) == ["Claws", "Tail"]
    assert sequence(devil, ["Claws"]) is None, "it holds no Tail: it can't make this Multiattack"
    bone = plan_of("The bone devil makes two Claw attacks and one Infernal Sting attack.", "Bone Devil")
    assert bone is not None and bone.total == 3
    assert summary(bone, ["Claw", "Claw", "Infernal Sting"]) == "2 Claw and 1 Infernal Sting attacks"


def test_what_it_uses_besides_is_named_and_a_second_sentence_passed_over() -> None:
    behir = plan_of("The behir makes one Bite attack and uses Constrict.", "Behir")
    assert behir == Plan((Strikes(1, ("Bite",)),), ("Constrict",))
    assert summary(behir, ["Bite"]) == "1 Bite attack; also uses Constrict (not resolved here)"
    dragon = plan_of(
        "The adult black dragon makes three Rend attacks. It can replace one attack with a use of Spellcasting to cast Melf's Acid Arrow (level 3 version).",
        "Adult Black Dragon",
    )
    assert dragon == Plan((Strikes(3, ("Rend",)),))


def test_text_it_cannot_read_has_no_plan() -> None:
    assert plan_of("The hydra makes as many Bite attacks as it has heads.", "Hydra") is None, "a count it can't read"
    assert plan_of("The ogre makes two Greatclub attacks.", "Animated Armor") is None, "another creature's text"
    assert plan_of(None, "Ogre") is None and plan_of("", "Ogre") is None


def test_a_count_in_figures_an_attack_named_without_the_word_and_a_form_note() -> None:
    assert plan_of("The chuul makes 2 Pincer attacks and uses Paralyzing Tentacles.", "Chuul") == Plan(
        (Strikes(2, ("Pincer",)),), ("Paralyzing Tentacles",)
    )
    bronze = plan_of("The ancient bronze dragon makes three Rend. It can replace one attack with a use of Spellcasting.", "Ancient Bronze Dragon")
    assert bronze == Plan((Strikes(3, ("Rend",)),))
    were = plan_of("The werebear makes two attacks, using Handaxe or Rend in any combination.", "Werebear")
    held = ["Handaxe (Humanoid or Hybrid Form Only)", "Bite (Bear or Hybrid Form Only)", "Rend (Bear or Hybrid Form Only)"]
    assert were is not None and sequence(were, held) == [held[0], held[0]], "its Handaxe, by name without the form note"
