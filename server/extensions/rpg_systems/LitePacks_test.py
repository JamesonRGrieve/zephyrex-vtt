# SPDX-License-Identifier: AGPL-3.0-or-later
"""The lite edition ships the open packs (@zephyrex/vtt-play/packs, imported by vttLite so an app's
bundler carries them). tools/foundry-bridge/srd5e.py writes both copies; this keeps them one."""

from pathlib import Path

from zephyrex.extensions.rpg_systems.Packs import PACKS_DIR

LITE_PACKS = Path(__file__).resolve().parents[3] / "client" / "packages" / "vtt-play" / "packs"


def test_the_lite_edition_ships_the_open_packs_unchanged() -> None:
    server = {path.name: path.read_bytes() for path in sorted(PACKS_DIR.glob("*.json"))}
    lite = {path.name: path.read_bytes() for path in sorted(LITE_PACKS.glob("*.json"))}
    assert server, "the open packs"
    assert sorted(lite) == sorted(server), "every open pack, and only those"
    assert all(lite[name] == server[name] for name in server), "byte for byte: regenerate with srd5e.py --pack, which writes both"
