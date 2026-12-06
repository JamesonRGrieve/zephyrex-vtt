# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_scene 008: scene_notes as a map's imported pins (Cartography DnD, 2026-12-06: the vault's
`maps:` pins never reached a scene): key (its place in the map's pins, so a re-import replaces it),
kind (transit, journal, item…) and floor (a transit's floor of the place it leads to).
Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "008_rpg_scene_scene_note_pins"
down_revision: Union[str, None] = "007_rpg_scene_scene_tile_stamps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("key", sa.String(), "An imported pin's place in its map's pins (pin:index)"),
    ("kind", sa.String(), "What an imported pin is: transit, journal, item…"),
    ("floor", sa.Integer(), "A transit's floor of the place it leads to"),
)


def upgrade() -> None:
    have = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("scene_notes")}
    missing = [one for one in COLUMNS if one[0] not in have]
    if missing:
        with op.batch_alter_table("scene_notes") as batch:
            for name, kind, comment in missing:
                batch.add_column(sa.Column(name, kind, nullable=True, comment=comment))


def downgrade() -> None:
    with op.batch_alter_table("scene_notes") as batch:
        for name, _, _ in reversed(COLUMNS):
            batch.drop_column(name)
