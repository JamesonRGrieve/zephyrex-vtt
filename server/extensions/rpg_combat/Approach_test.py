# SPDX-License-Identifier: AGPL-3.0-or-later
"""Approach.py: a melee attacker's move into reach on the grid, square by square (a diagonal one
square), never into another token's square or across a blocking wall; the Dash toward a target too
far to reach this turn; and no move at all when none gets closer."""

from zephyrex.extensions.rpg_combat.Approach import approach, occupied_by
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
