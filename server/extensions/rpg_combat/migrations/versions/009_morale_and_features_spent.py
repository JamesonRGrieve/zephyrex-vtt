# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat 009: combatants.morale, what a fighter's morale came to in this fight, and
character_states.features_spent, the uses of its features a character has spent since the rests that
give them back (operator, 2026-12-22: "Add the column" to both). Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "009_rpg_combat_morale_and_features_spent"
down_revision: Union[str, None] = "008_rpg_combat_combatant_grappled_by"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("combatants", "morale", "What its morale came to in this fight (causes held against, the one that broke it), as JSON text"),
    ("character_states", "features_spent", "Feature uses spent since the rests that give them back, by feature slug, as JSON text"),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for table, name, comment in COLUMNS:
        if name not in {column["name"] for column in inspector.get_columns(table)}:
            with op.batch_alter_table(table) as batch:
                batch.add_column(sa.Column(name, sa.Text(), nullable=True, comment=comment))


def downgrade() -> None:
    for table, name, _ in reversed(COLUMNS):
        with op.batch_alter_table(table) as batch:
            batch.drop_column(name)
