# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_dice 003: dice_states, a character's dice state: the inspiration they hold under their pack's
rule (the SRD 5.2's Heroic Inspiration), why it was last given, and the test they last rolled, which a
spent inspiration rerolls a die of (the operator, 2026-11-30: "a mechanic for inspiration for
excellent in-canon rp"). Inspector-guarded.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "003_rpg_dice_dice_states"
down_revision: Union[str, None] = "002_rpg_dice_location_loot"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_INFO = {"extension": "rpg_dice"}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("dice_states"):
        return
    op.create_table(
        "dice_states",
        sa.Column("person_id", sa.String(), sa.ForeignKey("persons.id"), nullable=True, comment="Optional foreign key to PersonModel"),
        sa.Column("inspiration", sa.Integer(), nullable=True, comment="Inspiration held (the SRD 5.2: at most 1)"),
        sa.Column("inspiration_reason", sa.String(), nullable=True, comment="Why it was last given"),
        sa.Column("last_test", sa.String(), nullable=True, comment="The test last rolled ({id, request, rolls}), as JSON text"),
        sa.Column("created_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("updated_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_by_user_id", sa.String(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        comment="A character's dice state: the inspiration held, and the test last rolled",
        info=TABLE_INFO,
    )
    op.create_index("ix_dice_states_deleted_at", "dice_states", ["deleted_at"], unique=False)
    op.create_index("ix_dice_states_person_id", "dice_states", ["person_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_dice_states_person_id", table_name="dice_states")
    op.drop_index("ix_dice_states_deleted_at", table_name="dice_states")
    op.drop_table("dice_states")
