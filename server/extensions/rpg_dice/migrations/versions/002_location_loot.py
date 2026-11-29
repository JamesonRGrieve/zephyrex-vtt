# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_dice 002: location_loots, that a campaign's location has had its generated loot and what it
was (the operator, 2026-11-29: every location has loot, authored and generated; the generated part
rolled once a playthrough on a homebrew table over the SRD's own). Inspector-guarded.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "002_rpg_dice_location_loot"
down_revision: Union[str, None] = "001_rpg_dice_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE_INFO = {"extension": "rpg_dice"}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("location_loots"):
        return
    op.create_table(
        "location_loots",
        sa.Column("campaign_id", sa.String(), sa.ForeignKey("campaigns.id"), nullable=True, comment="Optional foreign key to CampaignModel"),
        sa.Column("location_id", sa.String(), nullable=True, comment="The wiki location rolled for"),
        sa.Column("result", sa.String(), nullable=True, comment="What was rolled and placed, as JSON text"),
        sa.Column("created_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("updated_by_user_id", sa.String(), sa.ForeignKey("users.id"), nullable=True, comment="Optional foreign key to UserModel"),
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_by_user_id", sa.String(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        comment="A location's generated loot, rolled once a playthrough (homebrew table over the SRD's)",
        info=TABLE_INFO,
    )
    op.create_index("ix_location_loots_deleted_at", "location_loots", ["deleted_at"], unique=False)
    op.create_index("ix_location_loots_campaign_id", "location_loots", ["campaign_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_location_loots_campaign_id", table_name="location_loots")
    op.drop_index("ix_location_loots_deleted_at", table_name="location_loots")
    op.drop_table("location_loots")
