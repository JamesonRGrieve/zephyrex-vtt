# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat 008: combatants.grappled_by, who grapples a combatant in this fight (a person id): set by a
grapple, cleared when it escapes, when its grappler falls or moves out of range, and when the fight
ends. It gives the Grappled condition's "Disadvantage on attack rolls against any target other than the
grappler" and the escape's DC (operator, 2026-12-14: a fight-scoped column). Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "008_rpg_combat_combatant_grappled_by"
down_revision: Union[str, None] = "007_rpg_combat_encounter_last_hostile_round"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    have = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("combatants")}
    if "grappled_by" not in have:
        with op.batch_alter_table("combatants") as batch:
            batch.add_column(
                sa.Column(
                    "grappled_by",
                    sa.String(),
                    nullable=True,
                    comment="Who grapples it in this fight (a person id); cleared when the grapple or the fight ends",
                )
            )


def downgrade() -> None:
    with op.batch_alter_table("combatants") as batch:
        batch.drop_column("grappled_by")
