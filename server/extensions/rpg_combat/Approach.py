# SPDX-License-Identifier: AGPL-3.0-or-later
"""Moving into reach for a melee attack on a scene's grid, by the pack's movement rules (srd-5e's
``movement``, from the SRD: on your turn you move up to your Speed; Dash gives extra movement equal to
your Speed; you can't willingly end a move in another creature's space).

A combatant steps square by square (a diagonal one square, as Reach.py counts distance) toward the
nearest place from which its weapon reaches the target. It never steps into a square another token
covers (passing through an ally's space isn't modelled) or across a wall that blocks movement (the
check a player's own move gets, rpg_scene.Vision.blocks_move), and it stays on the scene.

Not modelled: Opportunity Attacks, Difficult Terrain, movement split around the attack, and movement
already spent on the turn by another move (it isn't tracked yet). Pure: positions, walls and rules are
passed in.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Optional

from zephyrex.extensions.rpg_combat.Reach import Spot, feet_between

Cell = tuple[int, int]
STEPS: tuple[Cell, ...] = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))


@dataclass(frozen=True)
class Approach:
    """Where a combatant ends up: its path (top-left squares, the start first), the squares moved,
    whether it took the Dash to get there, and how far it then is from the target, and whether its
    weapon reaches."""

    path: tuple[Cell, ...]
    squares: int
    dashed: bool
    distance_ft: int
    reached: bool

    @property
    def moved(self) -> bool:
        return self.squares > 0


def occupied_by(spots: Iterable[Spot]) -> set[Cell]:
    """The squares other tokens cover."""
    return {(spot.column + dx, spot.row + dy) for spot in spots for dx in range(spot.width) for dy in range(spot.height)}


def routes(
    mover: Spot,
    limit: int,
    occupied: set[Cell],
    columns: int,
    rows: int,
    blocked: Callable[[Cell, Cell], bool],
) -> dict[Cell, tuple[int, Optional[Cell]]]:
    """Every top-left square the mover can reach within ``limit`` squares: its cost and the square it
    came from (a breadth-first search, each step one square)."""
    found: dict[Cell, tuple[int, Optional[Cell]]] = {(mover.column, mover.row): (0, None)}
    queue = deque([(mover.column, mover.row)])

    def free(cell: Cell) -> bool:
        column, row = cell
        if column < 0 or row < 0 or column + mover.width > columns or row + mover.height > rows:
            return False
        return not any((column + dx, row + dy) in occupied for dx in range(mover.width) for dy in range(mover.height))

    while queue:
        here = queue.popleft()
        cost = found[here][0]
        if cost >= limit:
            continue
        for dx, dy in STEPS:
            there = (here[0] + dx, here[1] + dy)
            if there in found or not free(there) or blocked(here, there):
                continue
            found[there] = (cost + 1, here)
            queue.append(there)
    return found


def _path(found: dict[Cell, tuple[int, Optional[Cell]]], end: Cell) -> tuple[Cell, ...]:
    steps = [end]
    while (previous := found[steps[-1]][1]) is not None:
        steps.append(previous)
    return tuple(reversed(steps))


def approach(
    mover: Spot,
    target: Spot,
    reach_ft: int,
    speed_squares: int,
    dash: bool,
    occupied: set[Cell],
    columns: int,
    rows: int,
    grid_distance: float,
    blocked: Callable[[Cell, Cell], bool],
    found: Optional[dict[Cell, tuple[int, Optional[Cell]]]] = None,
) -> Optional[Approach]:
    """The mover's best move toward ``target``: the nearest square (fewest squares moved) within its
    Speed from which ``reach_ft`` reaches it; else, with ``dash`` (the Dash: twice the Speed, no
    attack), the square within that that ends closest to the target. None when no move gets it any
    closer. ``found`` is routes() already searched from the mover to at least the limit this move
    needs (its Speed, twice that with ``dash``), so every target of one turn shares one search; a
    breadth-first search to a farther limit gives the same costs for the nearer squares."""

    def at(cell: Cell) -> Spot:
        return Spot(cell[0], cell[1], mover.width, mover.height)

    start = (mover.column, mover.row)
    now = feet_between(mover, target, grid_distance)
    limit = speed_squares * (2 if dash else 1)
    if found is None:
        found = routes(mover, limit, occupied, columns, rows, blocked)
    else:
        found = {cell: step for cell, step in found.items() if step[0] <= limit}
    reaching = [
        (cost, cell) for cell, (cost, _) in found.items() if cost <= speed_squares and feet_between(at(cell), target, grid_distance) <= reach_ft
    ]
    if reaching:
        cost, cell = min(reaching, key=lambda one: (one[0], one[1][1], one[1][0]))
        return Approach(_path(found, cell), cost, False, feet_between(at(cell), target, grid_distance), True)
    if not dash:
        return None
    # Out of reach this turn: the Dash, to the square that ends closest (then the fewest squares moved).
    cell = min(found, key=lambda one: (feet_between(at(one), target, grid_distance), found[one][0], one[1], one[0]))
    distance = feet_between(at(cell), target, grid_distance)
    if cell == start or distance >= now:
        return None
    return Approach(_path(found, cell), found[cell][0], True, distance, distance <= reach_ft)
