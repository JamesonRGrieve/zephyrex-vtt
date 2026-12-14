# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_traits 009: the fifth-edition SRD's tools, one per tool of the srd-5e pack
(rpg_systems/packs/srd-5e.json's tools), as trait templates of kind ``tool`` (the tool's slug,
``thieves-tools``). A character proficient with a tool holds a PersonTrait row of it at rank 1, as a
proficient skill or saving throw is held: the builder writes the class's and background's (build_pregen,
finish_build), and a check with the tool adds the Proficiency Bonus where the sheet holds one
(rpg_dice, Zephyrex RPG scen203: a rogue's lock-pick was a plain Dexterity check).

Written as the framework's SYSTEM user, as 005-008 are. A template already there (same system, kind
and slug) is left as it is; with no srd-5e system, it does nothing. The downgrade removes only the
templates nobody has changed since.
"""

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence, Union

import sqlalchemy as sa
from alembic import op
from zephyrex.lib.Environment import env

revision: str = "009_rpg_traits_seed_srd_5e_tools"
down_revision: Union[str, None] = "008_rpg_traits_seed_srd_5e_saves"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PACK_FILE = Path(__file__).resolve().parents[3] / "rpg_systems" / "packs" / "srd-5e.json"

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


def _templates(pack: dict[str, Any]) -> list[dict[str, str]]:
    return [
        {
            "kind": "tool",
            "slug": one["slug"],
            "name": one["name"],
            "description": f"Proficiency with {one['name']}. {pack['source']}, Tools.",
        }
        for one in pack.get("tools") or []
    ]


def _system_id(pack: dict[str, Any]) -> str | None:
    row = op.get_bind().execute(sa.select(game_systems.c.id).where(game_systems.c.slug == pack["system"])).first()
    return None if row is None else str(row[0])


def upgrade() -> None:
    pack = json.loads(PACK_FILE.read_text())
    system_id = _system_id(pack)
    if system_id is None:
        return
    bind = op.get_bind()
    present = {
        (row[0], row[1])
        for row in bind.execute(sa.select(traits.c.kind, traits.c.slug).where(traits.c.game_system_id == system_id))
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    rows = [
        {
            "id": str(uuid.uuid4()),
            **one,
            "game_system_id": system_id,
            "campaign_id": None,
            "created_by_user_id": env("SYSTEM_ID"),
            "created_at": now,
        }
        for one in _templates(pack)
        if (one["kind"], one["slug"]) not in present
    ]
    if rows:
        op.bulk_insert(traits, rows)


def downgrade() -> None:
    pack = json.loads(PACK_FILE.read_text())
    system_id = _system_id(pack)
    if system_id is None:
        return
    op.execute(traits.delete().where(traits.c.game_system_id == system_id, traits.c.kind == "tool", traits.c.updated_at.is_(None)))
