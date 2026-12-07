# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat 007: encounters.last_hostile_round, the last round in which a combatant attacked or cast
a harmful spell, from which order and current_encounter report quiet_rounds (Zephyrex RPG, 2026-12-07:
a fight's end read from its story lines ended fights early). Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "007_rpg_combat_encounter_last_hostile_round"
down_revision: Union[str, None] = "006_rpg_combat_character_spell_slots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    have = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("encounters")}
    if "last_hostile_round" not in have:
        with op.batch_alter_table("encounters") as batch:
            batch.add_column(
                sa.Column(
                    "last_hostile_round",
                    sa.Integer(),
                    nullable=True,
                    comment="The last round in which a combatant attacked or cast a harmful spell (take_combat_action)",
                )
            )


def downgrade() -> None:
    with op.batch_alter_table("encounters") as batch:
        batch.drop_column("last_hostile_round")
