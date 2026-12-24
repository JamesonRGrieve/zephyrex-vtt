# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_modules 002: indexes on module_records' entity_id and source_id, which every lookup of a
trait's record or a document's trait names; without them each was a pass over the whole table
(Zephyrex RPG's dev database, 2026-12-24: 34,031 such reads). An index already there under its name
is left as it is: that database has had ix_module_records_entity_id since before this migration.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "002_rpg_modules_module_record_indexes"
down_revision: Union[str, None] = "001_rpg_modules_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "module_records"
COLUMNS = ("entity_id", "source_id")


def _indexes() -> set[str]:
    return {str(index["name"]) for index in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    present = _indexes()
    for column in COLUMNS:
        if f"ix_{TABLE}_{column}" not in present:
            op.create_index(f"ix_{TABLE}_{column}", TABLE, [column], unique=False)


def downgrade() -> None:
    present = _indexes()
    for column in COLUMNS:
        if f"ix_{TABLE}_{column}" in present:
            op.drop_index(f"ix_{TABLE}_{column}", table_name=TABLE)
