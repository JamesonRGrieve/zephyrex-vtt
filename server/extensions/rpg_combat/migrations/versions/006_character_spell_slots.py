# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_combat 006: character_states.slots_spent and pact_spent, the spell slots a caster has spent
since their last Long Rest (Pact Magic's, a Short Rest) (Zephyrex VTT, 2026-12-04: levelled spells
spend them). Inspector-guarded."""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "006_rpg_combat_character_spell_slots"
down_revision: Union[str, None] = "005_rpg_combat_character_states"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = (
    ("slots_spent", sa.Text(), "Spell slots spent since the last Long Rest, by slot level, as JSON text"),
    ("pact_spent", sa.Integer(), "Pact Magic slots spent since the last Short or Long Rest"),
)


def upgrade() -> None:
    have = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("character_states")}
    missing = [one for one in COLUMNS if one[0] not in have]
    if missing:
        with op.batch_alter_table("character_states") as batch:
            for name, kind, comment in missing:
                batch.add_column(sa.Column(name, kind, nullable=True, comment=comment))


def downgrade() -> None:
    with op.batch_alter_table("character_states") as batch:
        for name, _, _ in reversed(COLUMNS):
            batch.drop_column(name)
