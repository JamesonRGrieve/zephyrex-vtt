# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_scene 007: scene_tiles as a map's live stamps (the operator, 2026-12-03: stamps are never
flattened into the map's picture, and mutate with the game): key (its id in the map's features),
name, pack and path (its art), state and states (its art per state), surface (things are set on it).
Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "007_rpg_scene_scene_tile_stamps"
down_revision: Union[str, None] = "006_rpg_scene_scene_item_spots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("key", sa.String(), "The stamp's id in its map's features (key:level:index)"),
    ("name", sa.String(), "What it is"),
    ("pack", sa.String(), "The stamp pack its art is in"),
    ("path", sa.String(), "Its art's path under the pack's root"),
    ("state", sa.String(), "Its state now; none is as placed"),
    ("states", sa.Text(), "JSON {state: {pack, path} or null}"),
    ("surface", sa.Boolean(), "Things are set on it"),
)


def upgrade() -> None:
    have = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("scene_tiles")}
    missing = [one for one in COLUMNS if one[0] not in have]
    if missing:
        with op.batch_alter_table("scene_tiles") as batch:
            for name, kind, comment in missing:
                batch.add_column(sa.Column(name, kind, nullable=True, comment=comment))


def downgrade() -> None:
    with op.batch_alter_table("scene_tiles") as batch:
        for name, _, _ in reversed(COLUMNS):
            batch.drop_column(name)
