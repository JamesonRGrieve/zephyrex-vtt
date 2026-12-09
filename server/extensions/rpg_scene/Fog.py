# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fog memory's grid (#202, the operator's ruling 2026-12-09: "A: ScenePerceived table"): the cells a
character has seen on a scene's level, as a bitset over the scene's grid.

Cell (column, row) is bit ``row * columns + column``: byte ``bit // 8``, bit ``bit % 8`` counted from
the least significant. Stored zlib-compressed and base64 (``stored``/``loaded``); sent to a client as
the plain bitset in base64 (``wire``), which a browser reads without a decompressor.
"""

from __future__ import annotations

import base64
import binascii
import zlib
from collections.abc import Iterable


def empty(columns: int, rows: int) -> bytearray:
    return bytearray((max(0, columns) * max(0, rows) + 7) // 8)


def marked(bits: bytearray, columns: int, cells: Iterable[tuple[int, int]]) -> bytearray:
    """``bits`` with each cell in ``cells`` set (cells off the grid left out)."""
    rows = len(bits) * 8 // columns if columns else 0
    for column, row in cells:
        if 0 <= column < columns and 0 <= row < rows:
            index = row * columns + column
            bits[index // 8] |= 1 << (index % 8)
    return bits


def cells_of(bits: bytes, columns: int, rows: int) -> set[tuple[int, int]]:
    """The cells set in ``bits``."""
    return {
        (index % columns, index // columns)
        for index in range(columns * rows)
        if index // 8 < len(bits) and bits[index // 8] >> (index % 8) & 1
    }


def stored(bits: bytes) -> str:
    return base64.b64encode(zlib.compress(bytes(bits), 9)).decode("ascii")


def loaded(text: str | None, columns: int, rows: int) -> bytearray:
    """A stored grid, or an empty one when there is none, it can't be read or it isn't this size."""
    size = len(empty(columns, rows))
    if not text:
        return empty(columns, rows)
    try:
        bits = bytearray(zlib.decompress(base64.b64decode(text, validate=True)))
    except (binascii.Error, ValueError, zlib.error):
        return empty(columns, rows)
    return bits if len(bits) == size else empty(columns, rows)


def wire(bits: bytes) -> str:
    return base64.b64encode(bytes(bits)).decode("ascii")
