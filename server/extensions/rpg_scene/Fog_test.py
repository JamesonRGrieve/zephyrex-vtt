# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fog memory's pure parts: the cells a token sees now (Vision.explored) and the stored grid (Fog)."""

import base64

import zephyrex.extensions.rpg_scene.Fog as Fog
from zephyrex.extensions.rpg_scene.Vision import Light, Scene, Token, Wall, explored

# 5 by 3 cells of 100 px; a wall down x = 200.
WALL = Wall(id="w", points=[[200, 0], [200, 300]])


def _columns(*columns: int) -> set[tuple[int, int]]:
    return {(column, row) for column in columns for row in range(3)}


def test_a_token_sees_every_cell_whose_centre_it_sees() -> None:
    assert explored(Scene(), Token(id="a", x=0, y=0), [], [], 5, 3) == _columns(0, 1, 2, 3, 4)
    assert explored(Scene(), Token(id="a", x=0, y=0), [WALL], [], 5, 3) == _columns(0, 1), "not past the wall"
    assert explored(Scene(), Token(id="a", x=300, y=0), [WALL], [], 5, 3) == _columns(2, 3, 4)


def test_sight_range_and_the_dark_limit_it() -> None:
    near = explored(Scene(), Token(id="a", x=0, y=0, sight_range=5), [], [], 5, 3)
    assert near == {(0, 0), (1, 0), (0, 1)}, "5 ft reaches the next centre straight on, not diagonally"
    dark = Scene(global_illumination=False, darkness_level=1)
    assert explored(dark, Token(id="a", x=0, y=0), [], [], 5, 3) == set(), "no light, nothing seen"
    lamp = Light(id="l", x=450, y=150, bright=5)
    assert explored(dark, Token(id="a", x=0, y=0), [], [lamp], 5, 3) == {(4, 1), (3, 1), (4, 0), (4, 2)}


def test_a_grid_is_stored_and_read_back() -> None:
    bits = Fog.marked(Fog.empty(5, 3), 5, {(0, 0), (4, 2), (2, 1), (9, 9)})
    assert Fog.cells_of(bits, 5, 3) == {(0, 0), (4, 2), (2, 1)}, "a cell off the grid is left out"
    assert Fog.loaded(Fog.stored(bits), 5, 3) == bits
    assert Fog.cells_of(base64.b64decode(Fog.wire(bits)), 5, 3) == {(0, 0), (4, 2), (2, 1)}
    # (0, 0) is bit 0 and (2, 1) bit 1*5+2 = 7, both in byte 0; (4, 2) is bit 14: byte 1, bit 6.
    assert bytes(bits) == bytes([0b10000001, 0b01000000])


def test_a_grid_of_another_size_or_unreadable_is_empty() -> None:
    bits = Fog.marked(Fog.empty(5, 3), 5, {(1, 1)})
    assert Fog.loaded(Fog.stored(bits), 6, 3) == Fog.empty(6, 3)
    assert Fog.loaded("not base64!", 5, 3) == Fog.empty(5, 3)
    assert Fog.loaded(None, 5, 3) == Fog.empty(5, 3)
