# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_traits 007: the srd-5e pack's resources added since 006, as trait templates of the srd-5e
game system: Level (Zephyrex RPG, 2026-11-28: a rest's Hit Point Dice are one per level, and no
character had a level to count). The pack file is the source, as for 006; written as SYSTEM; a
template already there (same system, kind and slug) is left as it is; with no srd-5e system, it does
nothing. The downgrade removes only the templates nobody has changed since.
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from zephyrex.lib.Environment import env

revision: str = "007_rpg_traits_seed_srd_5e_level"
down_revision: Union[str, None] = "006_rpg_traits_seed_srd_5e_combat"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PACK_FILE = Path(__file__).resolve().parents[3] / "rpg_systems" / "packs" / "srd-5e.json"
SLUGS = ("level",)

game_systems = sa.table("game_systems", sa.column("id", sa.String), sa.column("slug", sa.String))
traits = sa.table(
    "traits",
    sa.column("id", sa.String),
    sa.column("name", sa.String),
    sa.column("description", sa.String),
    sa.column("kind", sa.String),
    sa.column("slug", sa.String),
    sa.column("game_system_id", sa.String),
    sa.column("campaign_id", sa.String),
    sa.column("created_by_user_id", sa.String),
    sa.column("created_at", sa.DateTime),
    sa.column("updated_at", sa.DateTime),
)


def _system_id(pack: dict) -> str | None:
    row = op.get_bind().execute(sa.select(game_systems.c.id).where(game_systems.c.slug == pack["system"])).first()
    return None if row is None else str(row[0])


def upgrade() -> None:
    pack = json.loads(PACK_FILE.read_text())
    system_id = _system_id(pack)
    if system_id is None:
        return
    bind = op.get_bind()
    present = {
        row[0]
        for row in bind.execute(
            sa.select(traits.c.slug).where(traits.c.game_system_id == system_id, traits.c.kind == "resource", traits.c.campaign_id.is_(None))
        )
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [
        {
            "id": str(uuid.uuid4()),
            "kind": "resource",
            "slug": one["slug"],
            "name": one["name"],
            "description": f"{pack['source']}, {one['cite']}.",
            "game_system_id": system_id,
            "campaign_id": None,
            "created_by_user_id": env("SYSTEM_ID"),
            "created_at": now,
        }
        for one in pack.get("resources") or []
        if one["slug"] in SLUGS and one["slug"] not in present
    ]
    if rows:
        op.bulk_insert(traits, rows)


def downgrade() -> None:
    pack = json.loads(PACK_FILE.read_text())
    system_id = _system_id(pack)
    if system_id is None:
        return
    op.get_bind().execute(
        traits.delete().where(
            traits.c.game_system_id == system_id,
            traits.c.kind == "resource",
            traits.c.slug.in_(SLUGS),
            traits.c.campaign_id.is_(None),
            traits.c.updated_at.is_(None),
        )
    )
