# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_scene 009: scene_perceiveds, fog memory (#202, the operator's ruling 2026-12-09: "A: ScenePerceived
table"): the cells a character has seen on a scene's level, one row per (scene, level, person), a
compressed bitset over the scene's grid. Inspector-guarded.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "009_rpg_scene_scene_perceiveds"
down_revision: Union[str, None] = "008_rpg_scene_scene_note_pins"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_INFO = {"extension": "rpg_scene"}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("scene_perceiveds"):
        return
    op.create_table(
        "scene_perceiveds",
        sa.Column("scene_id", sa.String(), sa.ForeignKey("scenes.id"), nullable=True, comment="Optional foreign key to SceneModel"),
        sa.Column("scene_level_id", sa.String(), sa.ForeignKey("scene_levels.id"), nullable=True, comment="Optional foreign key to SceneLevelModel"),
        sa.Column("person_id", sa.String(), sa.ForeignKey("persons.id"), nullable=True, comment="Optional foreign key to PersonModel"),
        sa.Column("grid_columns", sa.Integer(), nullable=True, comment="The scene's grid columns when the cells were seen"),
        sa.Column("grid_rows", sa.Integer(), nullable=True, comment="The scene's grid rows when the cells were seen"),
        sa.Column("cells", sa.String(), nullable=True, comment="The seen cells: a row-major bitset, zlib, base64 (Fog.py)"),
        sa.Column("created_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("updated_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_by_user_id", sa.String(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        comment="Fog memory: the cells a character has seen on a scene's level",
        info=TABLE_INFO,
    )
    op.create_index("ix_scene_perceiveds_deleted_at", "scene_perceiveds", ["deleted_at"], unique=False)
    op.create_index("ix_scene_perceiveds_scene_id", "scene_perceiveds", ["scene_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_scene_perceiveds_scene_id", table_name="scene_perceiveds")
    op.drop_index("ix_scene_perceiveds_deleted_at", table_name="scene_perceiveds")
    op.drop_table("scene_perceiveds")
