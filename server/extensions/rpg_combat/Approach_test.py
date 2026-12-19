# SPDX-License-Identifier: AGPL-3.0-or-later
"""Approach.py: a melee attacker's move into reach on the grid, square by square (a diagonal one
square), never into another token's square or across a blocking wall; the Dash toward a target too
far to reach this turn; and no move at all when none gets closer."""

from zephyrex.extensions.rpg_combat.Approach import approach, occupied_by, routes
from zephyrex.extensions.rpg_combat.Reach import Spot

OPEN = 20


def _never(here: tuple[int, int], there: tuple[int, int]) -> bool:
    return False


def _go(mover: Spot, target: Spot, *, reach: int = 5, speed: int = 6, occupied: set[tuple[int, int]] | None = None, blocked=_never):  # type: ignore[no-untyped-def]
    return approach(mover, target, reach, speed, True, (occupied or set()) | occupied_by([target]), OPEN, OPEN, 5, blocked)


def test_it_moves_to_the_nearest_square_that_reaches_and_attacks() -> None:
    made = _go(Spot(0, 0), Spot(5, 0))
    assert made is not None
    assert (made.path[0], made.path[-1], made.squares, made.dashed, made.reached, made.distance_ft) == ((0, 0), (4, 0), 4, False, True, 5)
    # A Reach weapon (10 feet) stops a square sooner.
    reach = _go(Spot(0, 0), Spot(5, 0), reach=10)
    assert reach is not None and (reach.path[-1], reach.squares, reach.reached) == ((3, 0), 3, True)
    # A diagonal is one square: three across and three down is three moves to adjacent.
    diagonal = _go(Spot(0, 0), Spot(4, 4))
    assert diagonal is not None and (diagonal.path[-1], diagonal.squares) == ((3, 3), 3)


def test_too_far_this_turn_it_dashes_toward_the_target_and_doesnt_attack() -> None:
    made = _go(Spot(0, 0), Spot(20 - 1, 0), speed=6)
    assert made is not None
    assert (made.dashed, made.squares, made.path[-1], made.distance_ft) == (True, 12, (12, 0), 35)
    assert made.reached is False
    # Within twice its Speed it ends beside the target, but a Dash spends the action: still no attack.
    near = _go(Spot(0, 0), Spot(10, 0), speed=6)
    assert near is not None and (near.dashed, near.path[-1], near.reached) == (True, (9, 0), True)


def test_it_never_ends_in_or_steps_through_another_tokens_square() -> None:
    made = _go(Spot(0, 0), Spot(3, 0), occupied={(2, 0)})
    assert made is not None and made.reached and not made.dashed
    assert (2, 0) not in made.path
    assert made.path[-1] in {(2, 1), (2, -1)}


def test_a_wall_that_blocks_movement_sends_it_around() -> None:
    # A wall between columns 2 and 3 on rows 0 to 2: the way round is through row 3.
    def wall(here: tuple[int, int], there: tuple[int, int]) -> bool:
        crosses = {here[0], there[0]} == {2, 3}
        return crosses and (here[1] <= 2 or there[1] <= 2)

    made = _go(Spot(0, 0), Spot(5, 0), speed=8, blocked=wall)
    assert made is not None and made.reached and not made.dashed
    for here, there in zip(made.path, made.path[1:]):
        assert not wall(here, there)
    # Down to row 3 (three squares), across the gap, and up beside the target: six.
    assert made.squares == 6


def test_no_move_when_none_gets_closer() -> None:
    boxed = {(1, 0), (0, 1), (1, 1)}
    assert _go(Spot(0, 0), Spot(5, 0), occupied=boxed) is None
    # Walled off from the target entirely: nothing to gain.
    assert _go(Spot(0, 0), Spot(5, 0), blocked=lambda here, there: there[0] >= 1) is None


def test_one_search_from_the_mover_answers_every_target_as_its_own_would() -> None:
    """Zephyrex RPG's probe198, 2026-12-13: a search per target cost seconds a call. One search to the
    Dash's limit gives every target, near or far, walled or not, the same move its own search gave."""

    def wall(here: tuple[int, int], there: tuple[int, int]) -> bool:
        return {here[0], there[0]} == {2, 3} and (here[1] <= 2 or there[1] <= 2)

    mover, speed = Spot(0, 0), 8
    targets = [Spot(5, 0), Spot(4, 4), Spot(15, 0), Spot(9, 9), Spot(1, 1)]
    occupied = occupied_by(targets)
    shared = routes(mover, 2 * speed, occupied, OPEN, OPEN, wall)
    for target in targets:
        alone = approach(mover, target, 5, speed, True, occupied, OPEN, OPEN, 5, wall)
        reused = approach(mover, target, 5, speed, True, occupied, OPEN, OPEN, 5, _never, found=shared)
        assert reused == alone, target


def test_a_wall_across_the_way_is_walked_round_on_the_dash_not_pressed_against() -> None:
    """Zephyrex RPG's scen298, 2026-12-19: with a wall between them, the square that ends closest was a
    dead end beside it, and the next turn had no move at all. The Dash follows the walking route."""
    from zephyrex.extensions.rpg_combat.Approach import walk

    # A wall between rows 4 and 5 from column 0 to column 12; the way round is past column 13.
    def wall(here: tuple[int, int], there: tuple[int, int]) -> bool:
        return {here[1], there[1]} == {4, 5} and min(here[0], there[0]) <= 12

    mover, target, speed = Spot(6, 5), Spot(6, 0), 2
    occupied = occupied_by([target])
    # By the square that ends closest, it can't get any closer: the old dead end.
    assert approach(mover, target, 5, speed, True, occupied, OPEN, OPEN, 5, wall) is None
    made = approach(mover, target, 5, speed, True, occupied, OPEN, OPEN, 5, wall, detour=8 * speed)
    assert made is not None and made.dashed and not made.reached and made.squares == 2 * speed
    for here, there in zip(made.path, made.path[1:]):
        assert not wall(here, there)
    whole = walk(mover, target, 5, 64, occupied, OPEN, OPEN, 5, wall)
    assert whole is not None
    # It went the way round, and its next turn carries on from there, as far again.
    end = Spot(made.path[-1][0], made.path[-1][1])
    rest = walk(end, target, 5, 64, occupied, OPEN, OPEN, 5, wall)
    assert rest is not None and len(rest) - 1 == len(whole) - 1 - made.squares
    again = approach(end, target, 5, speed, True, occupied, OPEN, OPEN, 5, wall, detour=8 * speed)
    assert again is not None and again.squares == 2 * speed
    # Walled off entirely, there is still no move.
    assert approach(mover, target, 5, speed, True, occupied, OPEN, OPEN, 5, lambda here, there: True, detour=8 * speed) is None
