# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_dice 004: dice_states.stat_block, the pack's stat block a character's sheet was built from
(npc_sheet), so combat attacks with the block's own natural weapons (Zephyrex RPG, 2026-12-01: a
scenario's monsters had no sheets, so no fight against them could end). Inspector-guarded.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "004_rpg_dice_dice_state_stat_block"
down_revision: Union[str, None] = "003_rpg_dice_dice_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


COMMENT = "The pack's stat block the sheet was built from (npc_sheet), by slug"


def upgrade() -> None:
    if "stat_block" not in {column["name"] for column in sa.inspect(op.get_bind()).get_columns("dice_states")}:
        with op.batch_alter_table("dice_states") as batch:
            batch.add_column(sa.Column("stat_block", sa.String(), nullable=True, comment=COMMENT))


def downgrade() -> None:
    with op.batch_alter_table("dice_states") as batch:
        batch.drop_column("stat_block")
