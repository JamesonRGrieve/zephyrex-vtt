# SPDX-License-Identifier: AGPL-3.0-or-later
"""rpg_scene: a scene, its tokens and walls (OBJECT_PLAN §4, the fields A23 needs first), and what a
token perceives there (``POST /v1/scene/{scene_id}/snapshot``, the ``scene_snapshot`` ability).

The server is the referee for sight too (docs/DESIGN.md, Principle 5): Vision.py decides what a
token sees, and only that leaves the server. A snapshot is for the campaign's GM, or the player whose
character the token is; anyone else gets the same 404 as a scene that doesn't exist. Past that, the
scene is read as the system, so every wall and token counts whoever made it.

The map a scene holds is zephyr-cartography's model, shared (operator, 2026-11-21; docs/DESIGN.md,
"zephyr-cartography, native here"): a scene's features are the scene-spec v1 kinds (region, stroke,
path, room, stamp, pin, label, zone, shape, token), kept as they are in ``scene_features``; and the
walls, lights, tiles, notes and regions they generate are records of their own, each naming the
feature that made it, so editing a feature re-syncs only its own records (the module's lifecycle
rule). Hand-placed records have no feature. Art (a background, a tile's image, terrain masks) is the
framework's attachments, not a column. Levels are modelled from the start; play uses one first.

Lights count in what a token sees (Vision.py): in a dark scene only what a light reaches is seen, and
a darkness source hides what's in it. Fog memory (#202): a player's view carries every grid cell
their character has seen on the scene's level (ScenePerceived, server-only), which the GM resets and
importing the scene's walls wipes. Not yet: elevation in sight, darkvision.
"""

from __future__ import annotations

import json
import math
import re

from typing import Any, ClassVar, Literal, Optional, Type

from fastapi import HTTPException, Response
from pydantic import BaseModel as PlainModel
from pydantic import AliasChoices, Field
from zephyrex.lib.OffLoop import call_off_loop
from zephyrex.lib.Rooms import room_of
from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager, PersonModel
from zephyrex.extensions.AbstractExtensionProvider import loaded_ability
from zephyrex.extensions.rpg_scene.Scopes import Person as ScopedPerson
from zephyrex.extensions.rpg_scene.Scopes import Place as ScopedPlace
from zephyrex.extensions.rpg_scene.Scopes import party_spot, scope as scope_of
from zephyrex.extensions.rpg_scene.Maps import MapError, decoded, picture, uvtt_picture, wall_cells
from zephyrex.extensions.rpg_scene.Uvtt import UvttError, read as read_uvtt
import zephyrex.extensions.rpg_scene.Fog as Fog
from zephyrex.extensions.rpg_scene.Vision import FULL_CIRCLE, Light, Scene, Token, Wall, blocks_move, explored, find_path, in_shape, perceive, shape_box, walk_layers
from zephyrex.extensions.rpg_core.BLL_RPGCore import CampaignManager, CampaignModel  # type: ignore[import-not-found]
from zephyrex.extensions.world_spatial.BLL_WorldSpatial import LocationManager, LocationModel  # type: ignore[import-not-found]
from zephyrex.lib.ContentNegotiation import skip_negotiation
from zephyrex.lib.CustomRoute import ExposeIn, custom_route
from zephyrex.lib.Environment import env
from zephyrex.logic.AbstractLogicManager.models import FieldComparison
from zephyrex.logic.AbstractLogicManager import (
    AbstractBLLManager,
    ApplicationModel,
    ModelMeta,
    NameMixinModel,
    StringSearchModel,
    UpdateMixinModel,
)
from zephyrex.pydantic2.fastapi import RouterMixin
from zephyrex.pydantic2.registry import BaseModel  # type: ignore[attr-defined]

DEFAULT_GRID_SIZE = 100.0
# The largest world_entities page the wiki takes: it reads one past a page to find the next, and
# its stores cap a read at 500.
WORLD_PAGE = 499
DEFAULT_GRID_DISTANCE = 5.0
MAX_WALL_POINTS = 256

Disposition = Literal["friendly", "neutral", "hostile", "secret"]
DoorType = Literal["none", "door", "secret", "window", "gate", "portcullis"]
DoorState = Literal["closed", "open", "locked", "barred", "broken"]
Restriction = Literal["none", "normal", "limited"]
Direction = Literal["both", "left", "right"]
# zephyr-cartography's scene-spec v1 feature kinds (@zephyrex/cartography is their source of truth).
FeatureKind = Literal["region", "stroke", "path", "room", "stamp", "pin", "label", "zone", "shape", "token"]
MAX_FEATURE_KEY = 200
# An uploaded picture's own address (the attachments extension's content route).
ASSET_PATH = re.compile(r"/v1/asset/([^/?#]+)/content")
# A scene's art comes back as its own bytes: out of content negotiation, as the asset route is.
skip_negotiation(r"/v1/scene/[^/]+/background")
skip_negotiation(r"/v1/scene/portrait/[^/]+")


class SceneModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    CampaignModel.Reference.Optional,
    LocationModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["SceneManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    width: Optional[int] = Field(None, description="Pixels")
    height: Optional[int] = Field(None, description="Pixels")
    grid_size: Optional[float] = Field(DEFAULT_GRID_SIZE, description="Pixels per grid cell")
    grid_distance: Optional[float] = Field(DEFAULT_GRID_DISTANCE, description="Distance units per cell")
    grid_units: Optional[str] = Field("ft", description="What the distance units are")
    token_vision: Optional[bool] = Field(True, description="Whether tokens see only what their sight allows")
    global_illumination: Optional[bool] = Field(True, description="Lit everywhere, whatever the darkness")
    darkness_level: Optional[float] = Field(0.0, description="0 (day) to 1 (pitch dark)")
    background_color: Optional[str] = Field(None, description="#rrggbb shown where there is no art")
    padding: Optional[float] = Field(0.0, description="Share of width and height around the map")
    splats: Optional[list[dict[str, Any]]] = Field(None, description="Terrain paint layers (cartography); masks are attachments")
    flags: Optional[dict[str, Any]] = Field(None, description="Other systems' data about the place, kept as given")
    entry_x: Optional[float] = Field(None, description="Where arrivals appear, pixels; none = the scene's centre")
    entry_y: Optional[float] = Field(None, description="Where arrivals appear, pixels; none = the scene's centre")
    is_active: Optional[bool] = Field(False, description="The campaign's current scene (one per campaign; activate)")
    background_url: Optional[str] = Field(None, description="The scene's map picture by link (battlemap art, set or generated)")
    floor: Optional[int] = Field(0, description="Which floor of its place this map is: 0 (or none) the one it opens on, then 1, 2…")
    table_comment: ClassVar[str] = "A playable area in a campaign: the battlemap a table plays on"

    class Create(BaseModel, CampaignModel.Reference.ID.Optional, LocationModel.Reference.ID.Optional):
        name: str = Field(...)
        width: Optional[int] = Field(None, ge=1)
        height: Optional[int] = Field(None, ge=1)
        grid_size: float = Field(DEFAULT_GRID_SIZE, gt=0)
        grid_distance: float = Field(DEFAULT_GRID_DISTANCE, gt=0)
        grid_units: str = "ft"
        token_vision: bool = True
        global_illumination: bool = True
        darkness_level: float = Field(0.0, ge=0, le=1)
        background_color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
        padding: float = Field(0.0, ge=0, le=1)
        splats: Optional[list[dict[str, Any]]] = None
        flags: Optional[dict[str, Any]] = None
        entry_x: Optional[float] = None
        entry_y: Optional[float] = None
        background_url: Optional[str] = Field(None, max_length=2000)
        floor: int = Field(0, ge=0, le=99)

    class Update(BaseModel):
        location_id: Optional[str] = None
        name: Optional[str] = None
        width: Optional[int] = Field(None, ge=1)
        height: Optional[int] = Field(None, ge=1)
        grid_size: Optional[float] = Field(None, gt=0)
        grid_distance: Optional[float] = Field(None, gt=0)
        grid_units: Optional[str] = None
        token_vision: Optional[bool] = None
        global_illumination: Optional[bool] = None
        darkness_level: Optional[float] = Field(None, ge=0, le=1)
        background_color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
        padding: Optional[float] = Field(None, ge=0, le=1)
        splats: Optional[list[dict[str, Any]]] = None
        flags: Optional[dict[str, Any]] = None
        entry_x: Optional[float] = None
        entry_y: Optional[float] = None
        background_url: Optional[str] = Field(None, max_length=2000)
        floor: Optional[int] = Field(None, ge=0, le=99)

    class Search(ApplicationModel.Search, CampaignModel.Reference.ID.Search, LocationModel.Reference.ID.Search):
        is_active: Optional[bool] = None
        name: Optional[StringSearchModel] = None


class SceneLevelModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    SceneModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """A floor of a scene, bottom to top by ``sort``, with its height band in the scene's units."""

    Manager: ClassVar[Type["SceneLevelManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    sort: Optional[int] = Field(0, description="Bottom to top")
    bottom: Optional[float] = Field(0.0, description="Floor elevation, distance units")
    top: Optional[float] = Field(None, description="Ceiling elevation, distance units; NULL = open")
    table_comment: ClassVar[str] = "A level (floor) of a scene"

    class Create(BaseModel, SceneModel.Reference.ID):
        name: str = Field(...)
        sort: int = 0
        bottom: float = 0.0
        top: Optional[float] = None

    class Update(BaseModel):
        name: Optional[str] = None
        sort: Optional[int] = None
        bottom: Optional[float] = None
        top: Optional[float] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search):
        pass


class SceneFeatureModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """One authored map feature, as zephyr-cartography's scene spec writes it: ``spec`` is the
    feature itself (its kind's fields), validated by @zephyrex/cartography where it is edited and
    imported. The server keeps it whole, so nothing the module knows is lost."""

    Manager: ClassVar[Type["SceneFeatureManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    kind: Optional[FeatureKind] = Field(None)
    key: Optional[str] = Field(None, description="The name other features use for this one")
    sort: Optional[int] = Field(0, description="Drawing order within its kind")
    spec: Optional[dict[str, Any]] = Field(None, description="The scene-spec v1 feature")
    table_comment: ClassVar[str] = "A map feature in zephyr-cartography's scene-spec model"

    class Create(BaseModel, SceneModel.Reference.ID, SceneLevelModel.Reference.ID.Optional):
        kind: FeatureKind = Field(...)
        key: Optional[str] = Field(None, max_length=MAX_FEATURE_KEY)
        sort: int = 0
        spec: dict[str, Any] = Field(...)

    class Update(BaseModel):
        key: Optional[str] = Field(None, max_length=MAX_FEATURE_KEY)
        sort: Optional[int] = None
        spec: Optional[dict[str, Any]] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneLevelModel.Reference.ID.Search):
        kind: Optional[StringSearchModel] = None


class SceneTokenModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    PersonModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["SceneTokenManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    x: Optional[float] = Field(0.0, description="Left edge, pixels")
    y: Optional[float] = Field(0.0, description="Top edge, pixels")
    width: Optional[float] = Field(1.0, description="Grid cells")
    height: Optional[float] = Field(1.0, description="Grid cells")
    elevation: Optional[float] = Field(0.0, description="Distance units (not yet used for sight)")
    rotation: Optional[float] = Field(0.0, description="Degrees clockwise from facing down the screen")
    sight_range: Optional[float] = Field(None, description="Distance units; NULL = unlimited")
    sight_angle: Optional[float] = Field(FULL_CIRCLE, description="Degrees of the sight cone")
    disposition: Optional[Disposition] = Field("neutral")
    is_hidden: Optional[bool] = Field(False, description="Hidden from players: never perceived")
    table_comment: ClassVar[str] = "A token on a scene; person_id is the character it stands for"

    class Create(
        BaseModel, SceneModel.Reference.ID.Optional, SceneLevelModel.Reference.ID.Optional, PersonModel.Reference.ID.Optional
    ):
        name: str = Field(...)
        x: float = 0.0
        y: float = 0.0
        width: float = Field(1.0, gt=0)
        height: float = Field(1.0, gt=0)
        elevation: float = 0.0
        rotation: float = 0.0
        sight_range: Optional[float] = Field(None, ge=0)
        sight_angle: float = Field(FULL_CIRCLE, gt=0, le=FULL_CIRCLE)
        disposition: Disposition = "neutral"
        is_hidden: bool = False

    class Update(BaseModel):
        name: Optional[str] = None
        x: Optional[float] = None
        y: Optional[float] = None
        width: Optional[float] = Field(None, gt=0)
        height: Optional[float] = Field(None, gt=0)
        elevation: Optional[float] = None
        rotation: Optional[float] = None
        sight_range: Optional[float] = Field(None, ge=0)
        sight_angle: Optional[float] = Field(None, gt=0, le=FULL_CIRCLE)
        disposition: Optional[Disposition] = None
        is_hidden: Optional[bool] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, PersonModel.Reference.ID.Search):
        name: Optional[StringSearchModel] = None


class SceneWallModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    SceneFeatureModel.Reference.Optional,
    metaclass=ModelMeta,
):
    Manager: ClassVar[Type["SceneWallManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    points: Optional[list[list[float]]] = Field(None, description="[[x, y], ...] pixels, a polyline")
    door_type: Optional[DoorType] = Field("none")
    door_state: Optional[DoorState] = Field("closed")
    sight_restriction: Optional[Restriction] = Field("normal")
    move_restriction: Optional[Restriction] = Field("normal")
    light_restriction: Optional[Restriction] = Field("normal")
    sound_restriction: Optional[Restriction] = Field("normal")
    direction: Optional[Direction] = Field("both", description="One-way walls block one side only")
    table_comment: ClassVar[str] = "A wall or door on a scene, as a polyline; scene_feature_id is the feature that made it"

    class Create(
        BaseModel, SceneModel.Reference.ID.Optional, SceneLevelModel.Reference.ID.Optional, SceneFeatureModel.Reference.ID.Optional
    ):
        points: list[list[float]] = Field(..., min_length=2, max_length=MAX_WALL_POINTS)
        door_type: DoorType = "none"
        door_state: DoorState = "closed"
        sight_restriction: Restriction = "normal"
        move_restriction: Restriction = "normal"
        light_restriction: Restriction = "normal"
        sound_restriction: Restriction = "normal"
        direction: Direction = "both"

    class Update(BaseModel):
        points: Optional[list[list[float]]] = Field(None, min_length=2, max_length=MAX_WALL_POINTS)
        door_type: Optional[DoorType] = None
        door_state: Optional[DoorState] = None
        sight_restriction: Optional[Restriction] = None
        move_restriction: Optional[Restriction] = None
        light_restriction: Optional[Restriction] = None
        sound_restriction: Optional[Restriction] = None
        direction: Optional[Direction] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneFeatureModel.Reference.ID.Search):
        pass


class SceneLightModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    SceneFeatureModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """A light, or a darkness source, at a point."""

    Manager: ClassVar[Type["SceneLightManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    x: Optional[float] = Field(0.0, description="Pixels")
    y: Optional[float] = Field(0.0, description="Pixels")
    bright: Optional[float] = Field(0.0, description="Bright radius, distance units")
    dim: Optional[float] = Field(0.0, description="Dim radius, distance units")
    angle: Optional[float] = Field(FULL_CIRCLE, description="Degrees of the cone")
    rotation: Optional[float] = Field(0.0, description="Degrees clockwise")
    color: Optional[str] = Field(None, description="#rrggbb, NULL for white")
    darkness: Optional[bool] = Field(False, description="A darkness source, not a light")
    walls: Optional[bool] = Field(True, description="Walls stop it")
    is_hidden: Optional[bool] = Field(False, description="Switched off")
    table_comment: ClassVar[str] = "A light or darkness source on a scene"

    class Create(
        BaseModel, SceneModel.Reference.ID, SceneLevelModel.Reference.ID.Optional, SceneFeatureModel.Reference.ID.Optional
    ):
        x: float = 0.0
        y: float = 0.0
        bright: float = Field(0.0, ge=0)
        dim: float = Field(0.0, ge=0)
        angle: float = Field(FULL_CIRCLE, gt=0, le=FULL_CIRCLE)
        rotation: float = 0.0
        color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
        darkness: bool = False
        walls: bool = True
        is_hidden: bool = False

    class Update(BaseModel):
        x: Optional[float] = None
        y: Optional[float] = None
        bright: Optional[float] = Field(None, ge=0)
        dim: Optional[float] = Field(None, ge=0)
        angle: Optional[float] = Field(None, gt=0, le=FULL_CIRCLE)
        rotation: Optional[float] = None
        color: Optional[str] = Field(None, pattern=r"^#[0-9a-fA-F]{6}$")
        darkness: Optional[bool] = None
        walls: Optional[bool] = None
        is_hidden: Optional[bool] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneFeatureModel.Reference.ID.Search):
        pass


class SceneTileModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    SceneFeatureModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """A placed image (a stamp's art, a baked terrain blend); the image is its ``art`` attachment."""

    Manager: ClassVar[Type["SceneTileManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    x: Optional[float] = Field(0.0, description="Left edge, pixels")
    y: Optional[float] = Field(0.0, description="Top edge, pixels")
    width: Optional[float] = Field(None, description="Pixels")
    height: Optional[float] = Field(None, description="Pixels")
    rotation: Optional[float] = Field(0.0, description="Degrees clockwise")
    sort: Optional[int] = Field(0, description="Drawing order")
    mirror_x: Optional[bool] = Field(False)
    mirror_y: Optional[bool] = Field(False)
    alpha: Optional[float] = Field(1.0, description="0 to 1")
    is_hidden: Optional[bool] = Field(False, description="Hidden from players")
    # A map's stamp, live (the operator, 2026-12-03: stamps are never flattened into the picture, and
    # mutate with the game): its art by pack and path (Stamps.stamp_url), a state and the art per state.
    key: Optional[str] = Field(None, description="The stamp's id in its map's features (key:level:index), so a re-import updates it in place")
    name: Optional[str] = Field(None, description="What it is (Round Tavern Table)")
    pack: Optional[str] = Field(None, description="The stamp pack its art is in (zephyr-cartography-assets)")
    path: Optional[str] = Field(None, description="Its art's path under the pack's root")
    state: Optional[str] = Field(None, description="Its state now (overturned, broken…); none is as placed")
    states: Optional[str] = Field(None, description="JSON {state: {pack, path} or null}: its art in each state; null is gone")
    surface: Optional[bool] = Field(False, description="Things are set on it (a table, a counter)")
    table_comment: ClassVar[str] = "An image placed on a scene"

    class Create(
        BaseModel, SceneModel.Reference.ID, SceneLevelModel.Reference.ID.Optional, SceneFeatureModel.Reference.ID.Optional
    ):
        x: float = 0.0
        y: float = 0.0
        width: float = Field(..., gt=0)
        height: float = Field(..., gt=0)
        rotation: float = 0.0
        sort: int = 0
        mirror_x: bool = False
        mirror_y: bool = False
        alpha: float = Field(1.0, ge=0, le=1)
        is_hidden: bool = False
        key: Optional[str] = Field(None, max_length=200)
        name: Optional[str] = Field(None, max_length=200)
        pack: Optional[str] = Field(None, max_length=100)
        path: Optional[str] = Field(None, max_length=500)
        state: Optional[str] = Field(None, max_length=60)
        states: Optional[str] = None
        surface: bool = False

    class Update(BaseModel):
        x: Optional[float] = None
        y: Optional[float] = None
        width: Optional[float] = Field(None, gt=0)
        height: Optional[float] = Field(None, gt=0)
        rotation: Optional[float] = None
        sort: Optional[int] = None
        mirror_x: Optional[bool] = None
        mirror_y: Optional[bool] = None
        alpha: Optional[float] = Field(None, ge=0, le=1)
        is_hidden: Optional[bool] = None
        key: Optional[str] = Field(None, max_length=200)
        name: Optional[str] = Field(None, max_length=200)
        pack: Optional[str] = Field(None, max_length=100)
        path: Optional[str] = Field(None, max_length=500)
        state: Optional[str] = Field(None, max_length=60)
        states: Optional[str] = None
        surface: Optional[bool] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneFeatureModel.Reference.ID.Search):
        pass


class SceneNoteModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    SceneFeatureModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """A map pin: text, and the wiki entity it opens; a sign is read on hover."""

    Manager: ClassVar[Type["SceneNoteManager"]] = None
    x: Optional[float] = Field(0.0, description="Pixels")
    y: Optional[float] = Field(0.0, description="Pixels")
    text: Optional[str] = Field(None)
    icon: Optional[str] = Field(None)
    size: Optional[float] = Field(None, description="Pixels")
    entity_type: Optional[str] = Field(None, description="The wiki entity the pin opens")
    entity_id: Optional[str] = Field(None)
    is_global: Optional[bool] = Field(False, description="Shown whatever a token can see")
    readable: Optional[bool] = Field(False, description="A sign: players read it on hover")
    is_hidden: Optional[bool] = Field(False, description="Hidden from players")
    key: Optional[str] = Field(None, description="An imported pin's place in its map's pins (pin:index): a re-import replaces these, never a hand-placed one")
    kind: Optional[str] = Field(None, description="What an imported pin is, as the vault says: transit, journal, item…")
    floor: Optional[int] = Field(None, description="A transit's floor of the place it leads to (entity_id): 0 the one it opens on")
    table_comment: ClassVar[str] = "A map pin on a scene"

    class Create(
        BaseModel, SceneModel.Reference.ID, SceneLevelModel.Reference.ID.Optional, SceneFeatureModel.Reference.ID.Optional
    ):
        x: float = 0.0
        y: float = 0.0
        text: Optional[str] = None
        icon: Optional[str] = None
        size: Optional[float] = Field(None, gt=0)
        entity_type: Optional[str] = None
        entity_id: Optional[str] = None
        is_global: bool = False
        readable: bool = False
        is_hidden: bool = False
        key: Optional[str] = None
        kind: Optional[str] = None
        floor: Optional[int] = Field(None, ge=0, le=99)

    class Update(BaseModel):
        x: Optional[float] = None
        y: Optional[float] = None
        text: Optional[str] = None
        icon: Optional[str] = None
        size: Optional[float] = Field(None, gt=0)
        entity_type: Optional[str] = None
        entity_id: Optional[str] = None
        is_global: Optional[bool] = None
        readable: Optional[bool] = None
        is_hidden: Optional[bool] = None
        key: Optional[str] = None
        kind: Optional[str] = None
        floor: Optional[int] = Field(None, ge=0, le=99)

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneFeatureModel.Reference.ID.Search):
        pass


class SceneRegionModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    NameMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    SceneFeatureModel.Reference.Optional,
    LocationModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """An area with behaviours: a zone, a hazard, a trap, stairs between levels, a ceiling, terrain
    that slows. ``shapes`` and ``behaviours`` keep the cartography model's form."""

    Manager: ClassVar[Type["SceneRegionManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    shapes: Optional[list[dict[str, Any]]] = Field(None)
    behaviours: Optional[list[dict[str, Any]]] = Field(None)
    is_hidden: Optional[bool] = Field(False, description="Hidden from players, behaviours off")
    table_comment: ClassVar[str] = "An area of a scene with behaviours"

    class Create(
        BaseModel,
        SceneModel.Reference.ID,
        SceneLevelModel.Reference.ID.Optional,
        SceneFeatureModel.Reference.ID.Optional,
        LocationModel.Reference.ID.Optional,
    ):
        name: Optional[str] = None
        shapes: list[dict[str, Any]] = Field(..., min_length=1)
        behaviours: list[dict[str, Any]] = Field(default_factory=list)
        is_hidden: bool = False

    class Update(BaseModel):
        name: Optional[str] = None
        location_id: Optional[str] = None
        shapes: Optional[list[dict[str, Any]]] = Field(None, min_length=1)
        behaviours: Optional[list[dict[str, Any]]] = None
        is_hidden: Optional[bool] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, SceneFeatureModel.Reference.ID.Search):
        pass


class ScopePlaceModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    CampaignModel.Reference.Optional,
    LocationModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """Where a place's marker sits on its parent's map at the scope above it (the town map's
    Halloway house), as fractions of that map. The wiki's places have no coordinates; this is the
    VTT's, pinned by the campaign's GM (place_on_scope)."""

    Manager: ClassVar[Type["ScopePlaceManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    x: Optional[float] = Field(None, description="Across its parent's map, 0 (left) to 1 (right)")
    y: Optional[float] = Field(None, description="Down its parent's map, 0 (top) to 1 (bottom)")
    table_comment: ClassVar[str] = "Where a place's marker sits on its parent's map, at the scope above it"

    class Create(BaseModel, CampaignModel.Reference.ID, LocationModel.Reference.ID):
        x: float = Field(..., ge=0, le=1)
        y: float = Field(..., ge=0, le=1)

    class Update(BaseModel):
        x: Optional[float] = Field(None, ge=0, le=1)
        y: Optional[float] = Field(None, ge=0, le=1)

    class Search(ApplicationModel.Search, CampaignModel.Reference.ID.Search, LocationModel.Reference.ID.Search):
        pass


class SceneItemSpotModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """Where a lying item (the wiki's item instance: a place, no point) is drawn on a scene: a fallen
    combatant's things where the body fell (drop_where_fallen)."""

    Manager: ClassVar[Type["SceneItemSpotManager"]] = None
    # Every account reads a system-level scenario's map (SYSTEM wrote it: vault_import --system) (server-framework 2bbeafdf).
    shared_when_system: ClassVar[bool] = True
    item_instance_id: Optional[str] = Field(None, description="The wiki's item instance lying here")
    x: Optional[float] = Field(None, description="Pixels")
    y: Optional[float] = Field(None, description="Pixels")
    table_comment: ClassVar[str] = "Where a lying item is drawn on a scene (a fallen combatant's things where the body fell)"

    class Create(BaseModel, SceneModel.Reference.ID):
        item_instance_id: str = Field(..., max_length=64)
        x: float
        y: float

    class Update(BaseModel):
        x: Optional[float] = None
        y: Optional[float] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search):
        item_instance_id: Optional[StringSearchModel] = None


class ScenePerceivedModel(
    ApplicationModel.Optional,
    UpdateMixinModel.Optional,
    SceneModel.Reference.Optional,
    SceneLevelModel.Reference.Optional,
    PersonModel.Reference.Optional,
    metaclass=ModelMeta,
):
    """Fog memory (#202, the operator's ruling 2026-12-09: "A: ScenePerceived table"): the cells a
    character has seen on a scene's level, one row per (scene, level, person). Written by the server
    as the character's view is drawn (the system's row: a player neither reads nor writes it
    directly: it has no routes); the GM resets it, and re-importing the scene's walls wipes it."""

    Manager: ClassVar[Type["ScenePerceivedManager"]] = None
    grid_columns: Optional[int] = Field(None, description="The scene's grid columns when the cells were seen")
    grid_rows: Optional[int] = Field(None, description="The scene's grid rows when the cells were seen")
    cells: Optional[str] = Field(None, description="The seen cells: a row-major bitset, zlib, base64 (Fog.py)")
    table_comment: ClassVar[str] = "Fog memory: the cells a character has seen on a scene's level"

    class Create(BaseModel, SceneModel.Reference.ID, SceneLevelModel.Reference.ID.Optional, PersonModel.Reference.ID):
        grid_columns: int = Field(..., ge=0)
        grid_rows: int = Field(..., ge=0)
        cells: str = ""

    class Update(BaseModel):
        grid_columns: Optional[int] = Field(None, ge=0)
        grid_rows: Optional[int] = Field(None, ge=0)
        cells: Optional[str] = None

    class Search(ApplicationModel.Search, SceneModel.Reference.ID.Search, PersonModel.Reference.ID.Search):
        pass


class MoveRequest(PlainModel):
    x: float
    y: float


class MoveEnvelope(PlainModel):
    move: MoveRequest


class MovedEnvelope(PlainModel):
    scene_token: dict[str, Any]


class PilotOut(PlainModel):
    person_id: str
    # The token, where it stands (its top-left, pixels) and on which scene; none when the target
    # place is on no map, so the character left the maps (its tokens removed).
    token_id: Optional[str] = None
    scene_id: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    arrived: bool = True
    # Cells still to walk, in scene units, when max_distance stopped it short.
    remaining: float = 0.0
    removed: int = 0
    location_id: Optional[str] = None


class MoveSceneRequest(PlainModel):
    scene_id: str = Field(description="The scene to move the token to (the same campaign's)")


class MoveSceneEnvelope(PlainModel):
    move_scene: MoveSceneRequest


class SceneTokenManager(AbstractBLLManager, RouterMixin):
    _model = SceneTokenModel

    def _trusted(self, manager: type[Any]) -> Any:
        return manager.trusted(self.model_registry)

    def move_for(self, token_id: str, body: MoveRequest) -> dict[str, Any]:
        """Move a token: the campaign's GM moves any token anywhere; a player moves their own
        character's token, never through a wall that blocks movement (a closed door, one-way from
        its closed side). Everyone else gets the same 404 as a missing token."""
        tokens = self._trusted(SceneTokenManager)
        try:
            token = tokens.get(id=token_id)
            scene = self._trusted(SceneManager).get(id=token.scene_id)
        except HTTPException:
            raise _not_found("SceneTokenModel") from None
        requester = str(self.requester.id)
        campaign = None
        if scene.campaign_id is not None:
            try:
                campaign = self._trusted(CampaignManager).get(id=scene.campaign_id)
            except HTTPException:
                campaign = None
        gm = requester in _campaign_gms(campaign)
        player = False
        if not gm and token.person_id is not None:
            try:
                person = self._trusted(PersonManager).get(id=token.person_id)
            except HTTPException:
                person = None
            player = requester in _controllers(self.model_registry, person)
        if not (gm or player):
            raise _not_found("SceneTokenModel")
        if not gm:
            grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
            half_w, half_h = float(token.width or 1) * grid / 2, float(token.height or 1) * grid / 2
            start = (float(token.x or 0) + half_w, float(token.y or 0) + half_h)
            end = (body.x + half_w, body.y + half_h)
            walls = [_wall(row) for row in self._trusted(SceneWallManager).list(scene_id=scene.id)]
            if blocks_move(start, end, walls) is not None:
                raise HTTPException(status_code=422, detail={"message": "A wall is in the way"})
        moved = tokens.update(id=token.id, x=body.x, y=body.y)
        # The person's wiki location follows their token.
        SceneManager(requester_id=str(self.requester.id), model_registry=self.model_registry).sync_location(moved, scene)
        return moved.model_dump(mode="json") if hasattr(moved, "model_dump") else dict(moved)

    @custom_route(
        method="POST",
        path="/{token_id}/move",
        input_model=MoveEnvelope,
        output_model=MovedEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Move a token: the GM's any token anywhere; a player's own, never through a wall",
    )
    def move_route(self, token_id: str, body: MoveEnvelope) -> MovedEnvelope:
        return MovedEnvelope(scene_token=self.move_for(token_id, body.move))

    @custom_route(
        method="POST",
        path="/{token_id}/move_scene",
        input_model=MoveSceneEnvelope,
        output_model=PilotOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Move a token to another scene of its campaign, at the entry on a free cell (the campaign's GM)",
    )
    def move_scene_route(self, token_id: str, body: MoveSceneEnvelope) -> PilotOut:
        scenes = SceneManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        return scenes.move_token_to_scene_for(token_id, body.move_scene.scene_id)


class SceneWallManager(AbstractBLLManager, RouterMixin):
    _model = SceneWallModel


class SceneLevelManager(AbstractBLLManager, RouterMixin):
    _model = SceneLevelModel


class SceneFeatureManager(AbstractBLLManager, RouterMixin):
    _model = SceneFeatureModel


class SceneLightManager(AbstractBLLManager, RouterMixin):
    _model = SceneLightModel


class SceneTileManager(AbstractBLLManager, RouterMixin):
    _model = SceneTileModel


class SceneNoteManager(AbstractBLLManager, RouterMixin):
    _model = SceneNoteModel


class SceneRegionManager(AbstractBLLManager, RouterMixin):
    _model = SceneRegionModel


class ScopePlaceManager(AbstractBLLManager, RouterMixin):
    _model = ScopePlaceModel


class SceneItemSpotManager(AbstractBLLManager, RouterMixin):
    _model = SceneItemSpotModel


class ScenePerceivedManager(AbstractBLLManager):
    """No routes of its own: only the server reads and writes fog memory (view_for, reset_fog_for)."""

    _model = ScenePerceivedModel


SceneTokenModel.Manager = SceneTokenManager
SceneWallModel.Manager = SceneWallManager
SceneLevelModel.Manager = SceneLevelManager
SceneFeatureModel.Manager = SceneFeatureManager
SceneLightModel.Manager = SceneLightManager
SceneTileModel.Manager = SceneTileManager
SceneNoteModel.Manager = SceneNoteManager
SceneRegionModel.Manager = SceneRegionManager
ScopePlaceModel.Manager = ScopePlaceManager
SceneItemSpotModel.Manager = SceneItemSpotManager
ScenePerceivedModel.Manager = ScenePerceivedManager

ALL_MODELS: list[type] = [
    SceneModel,
    SceneLevelModel,
    SceneFeatureModel,
    SceneTokenModel,
    SceneWallModel,
    SceneLightModel,
    SceneTileModel,
    SceneNoteModel,
    SceneRegionModel,
    ScopePlaceModel,
    SceneItemSpotModel,
    ScenePerceivedModel,
]


# ---------------------------------------------------------------------------
# What a token perceives
# ---------------------------------------------------------------------------


class SnapshotRequest(PlainModel):
    token_id: str


class SnapshotEnvelope(PlainModel):
    snapshot: SnapshotRequest


class SeenToken(PlainModel):
    id: str
    name: Optional[str]
    person_id: Optional[str]
    disposition: Optional[str]
    distance: float


class SeenDoor(PlainModel):
    id: str
    door_type: str
    door_state: str


class SnapshotOut(PlainModel):
    scene_id: str
    viewer: str
    lit: bool
    units: str
    seen: list[SeenToken]
    doors: list[SeenDoor]


class SnapshotResultEnvelope(PlainModel):
    snapshot: SnapshotOut


# A location kind whose map is of an area (a town and up), not a building, room or battlemap ("region" is
# both a wilderness chart and a ford): its things lie on their own maps.
AREA_KINDS = frozenset({"system", "planet", "moon", "continent", "city", "district"})


class ViewRequest(PlainModel):
    # The token a player sees from; none for the GM's whole view, or a player's first own token.
    token_id: Optional[str] = None
    as_player: bool = Field(
        False,
        description="A player's view whoever asks: the campaign's GM sitting at a PC's seat sees what that PC does, "
        "no hidden tokens, only the doors it sees, no hidden stamps (Zephyrex RPG, 2026-12-08)",
    )


class ViewEnvelope(PlainModel):
    view: ViewRequest


class ViewToken(PlainModel):
    id: str
    name: Optional[str]
    person_id: Optional[str]
    disposition: Optional[str]
    x: float
    y: float
    width: float
    height: float
    rotation: float
    is_hidden: bool = False
    mine: bool = False
    picture_url: Optional[str] = None



class ViewWall(PlainModel):
    id: str
    points: list[list[float]]
    door_type: Optional[str]
    door_state: Optional[str]


class ViewTile(PlainModel):
    """A stamp drawn on the scene, in depth order (sort), with its art for its state now."""

    id: str
    key: Optional[str] = None
    name: Optional[str] = None
    url: str
    fallback_url: Optional[str] = Field(None, description="Its art as placed, when its state's art differs: drawn if that won't load")
    x: float
    y: float
    width: float
    height: float
    rotation: float = 0.0
    mirror_x: bool = False
    mirror_y: bool = False
    alpha: float = 1.0
    sort: int = 0
    state: Optional[str] = None
    surface: bool = False
    is_hidden: bool = False


class ViewItem(PlainModel):
    """A thing lying on the scene (the wiki's item instance with no owner at a place this scene
    shows), drawn at its square so it can be picked up from the map."""

    id: str = Field(description="The item instance")
    item_id: Optional[str] = None
    name: str
    quantity: int = 1
    x: float
    y: float
    location_id: Optional[str] = None
    picture_url: Optional[str] = None
    stamp_url: Optional[str] = Field(None, description="The stamp it's drawn with on the map, where it has one")
    places: list[list[float]] = Field(
        default_factory=list, description="Set out on tables: where each shown one stands (centres, scene pixels); none lies in a pile at x, y"
    )


class ExploredOut(PlainModel):
    """Fog memory: every cell the viewing character has seen on this scene's level, now included."""

    columns: int
    rows: int
    cells: str = Field(description="A row-major bitset in base64: cell (c, r) is bit r*columns+c, byte bit//8, bit bit%8 from the lowest")
    visible: str = Field("", description="The cells the token sees now, the same way: those remembered and not here are drawn dimmed")


class ViewOut(PlainModel):
    scene_id: str
    name: Optional[str]
    width: Optional[int]
    height: Optional[int]
    grid_size: float
    grid_distance: float
    grid_units: str
    background_color: Optional[str]
    gm: bool
    viewer: Optional[str]
    lit: bool
    tokens: list[ViewToken]
    walls: list[ViewWall]
    background_url: Optional[str] = None
    items: list[ViewItem] = Field(default_factory=list, description="Things lying here, to pick up from the map")
    tiles: list[ViewTile] = Field(default_factory=list, description="The map's stamps, drawn over its base in sort order")
    explored: Optional[ExploredOut] = Field(
        None, description="A player's view only: what the character has seen here before (fog memory), drawn dimmed outside sight"
    )


class ResetFogRequest(PlainModel):
    person_id: Optional[str] = Field(None, description="One character's memory; none for everyone's on the scene")


class ResetFogEnvelope(PlainModel):
    reset_fog: ResetFogRequest


class ResetFogOut(PlainModel):
    scene_id: str
    removed: int


class ViewResultEnvelope(PlainModel):
    view: ViewOut


class SceneTokenOut(PlainModel):
    token_id: str
    name: Optional[str]
    entity_id: Optional[str]
    hidden: bool


class SceneTokensOut(PlainModel):
    scene_tokens: list[SceneTokenOut]


class StampStateOut(PlainModel):
    id: str
    key: Optional[str] = None
    name: Optional[str] = None
    state: Optional[str] = Field(None, description="Its state now; none is as placed")
    states: list[str] = Field(default_factory=list, description="The states its art names (overturned, broken…)")
    gone: bool = Field(False, description="Its state's art is none: not drawn on the map")
    is_hidden: bool = False


class StampsEnvelope(PlainModel):
    stamps: list[StampStateOut]


class StampsRequestEnvelope(PlainModel):
    # Nothing to say beyond the scene in the path; a POST's typed body all the same.
    stamps: dict[str, Any] = Field(default_factory=dict)


class StampChange(PlainModel):
    stamp: str = Field(description="Its id, its features id, or its name when only one stamp has it")
    state: Optional[str] = Field(None, description='One of its states, or "" for as placed; none leaves it')
    is_hidden: Optional[bool] = None


class StampChangeEnvelope(PlainModel):
    stamp: StampChange


class StampChangedEnvelope(PlainModel):
    stamp: StampStateOut


class ActivateEnvelope(PlainModel):
    # Nothing to say beyond the scene in the path; a POST's typed body all the same.
    activate: dict[str, Any] = Field(default_factory=dict)


class CurrentRequest(PlainModel):
    campaign_id: str


class CurrentEnvelope(PlainModel):
    current: CurrentRequest


class PlaceRequest(PlainModel):
    person_id: str
    near_person_id: Optional[str] = Field(None, description="Beside this person's token on the scene")
    x: Optional[float] = Field(None, description="Or at this point, pixels")
    y: Optional[float] = None


class PlaceEnvelope(PlainModel):
    place: PlaceRequest


class RemoveRequest(PlainModel):
    person_id: str


class RemoveEnvelope(PlainModel):
    remove: RemoveRequest


class RemoveOut(PlainModel):
    scene_id: str
    person_id: str
    removed: bool = Field(description="Whether they had a token on the scene to take off")


class CopyRequest(PlainModel):
    from_campaign_id: str
    to_campaign_id: str
    id_map: dict[str, str] = Field(default_factory=dict, description="Source wiki ids (persons, locations) to the copies'")


class CopyEnvelope(PlainModel):
    copy_scenes: CopyRequest


class CopiedEnvelope(PlainModel):
    scenes: list["SceneSummary"]


class SceneSummary(PlainModel):
    id: str
    name: Optional[str]
    campaign_id: Optional[str]
    location_id: Optional[str]
    width: Optional[int]
    height: Optional[int]
    grid_size: float
    background_url: Optional[str] = Field(None, description="What the map draws under its grid: the scene's own picture, else its place's")
    floor: int = Field(0, description="Which floor of its place this map is (0, the one it opens on)")



class CurrentOut(PlainModel):
    scene: Optional[SceneSummary]


CopiedEnvelope.model_rebuild()


class ScopeRequest(PlainModel):
    campaign_id: str
    location_id: Optional[str] = Field(None, description="The place to show; none is the current scene's, else the party's")
    as_player: bool = Field(False, description="As the party knows it, whoever asks (the GM at a PC's seat)")


class ScopeEnvelope(PlainModel):
    scope: ScopeRequest


class ScopePerson(PlainModel):
    person_id: str
    name: str
    picture: Optional[str] = Field(None, description="Their portrait (the wiki's picture: a link, else their newest upload)")
    last_known: bool = Field(False, description="Shown where the party last saw them, not where they are (drawn with a cloudy border)")


class ScopePlace(PlainModel):
    id: str
    name: str
    kind: Optional[str] = Field(None, description="The wiki's location kind: region, city, building, room…")
    picture: Optional[str] = Field(None, description="The place's illustration (a thumbnail; never its map)")


class ScopeMarker(PlainModel):
    location_id: str
    name: str
    kind: Optional[str]
    picture: Optional[str]
    x: float = Field(description="Across the scope's map, 0 to 1")
    y: float = Field(description="Down the scope's map, 0 to 1")
    placed: bool = Field(description="Pinned by the GM or from a region of the map; false is an even layout")
    people: list[ScopePerson] = Field(description="The NPCs in it, however deep (the parlour's count for the house)")
    count: int
    last_known: bool = Field(False, description="Everyone in it is where the party last saw them, not seen there now")


class ScopeParty(PlainModel):
    location_id: str = Field(description="The place inside the scope they are in, or the scope's own")
    x: float
    y: float
    people: list[ScopePerson]


class ScopeBackground(PlainModel):
    url: Optional[str] = Field(None, description="The map art: the scope's scene's picture; none draws a labelled placeholder")
    scene_id: Optional[str] = Field(None, description="The campaign's scene of this place, to play on")
    label: str = Field(description="The place's name, for the placeholder and the map's corner")


class ScopeOut(PlainModel):
    campaign_id: str
    location: ScopePlace
    scope: Optional[str] = Field(None, description="The place's kind: the level shown")
    parent: Optional[ScopePlace] = Field(None, description="Scoping out shows this; none at the top")
    path: list[ScopePlace] = Field(description="The top place down to this one")
    background: ScopeBackground
    markers: list[ScopeMarker] = Field(description="Each place inside it that NPCs are in, their group token")
    parties: list[ScopeParty] = Field(default_factory=list, description="The party's group(s) where they are (a split party is several)")
    here: list[ScopePerson] = Field(description="NPCs at this place itself, in no place inside it")


class PlaceOnScopeRequest(PlainModel):
    campaign_id: str
    location_id: str = Field(description="The place whose marker moves (on its parent's map)")
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class PlaceOnScopeEnvelope(PlainModel):
    place_on_scope: PlaceOnScopeRequest


class StampArt(PlainModel):
    pack: str = Field(..., max_length=100)
    path: str = Field(..., max_length=500)


class StampIn(PlainModel):
    """One of a map's stamps, as the composer's features file gives it (scene pixels, its top-left)."""

    id: Optional[str] = Field(None, max_length=200, description="Its id in the features (key:level:index): a re-import updates it in place")
    name: Optional[str] = Field(None, max_length=200)
    pack: str = Field(..., max_length=100)
    path: str = Field(..., max_length=500)
    x: float
    y: float
    width: float = Field(..., gt=0)
    height: float = Field(..., gt=0)
    rotation: float = 0.0
    mirror: bool = False
    sort: int = 0
    states: Optional[dict[str, Optional[StampArt]]] = Field(None, description="Its art in each state (overturned, broken…); null is gone")
    is_hidden: bool = Field(
        False,
        validation_alias=AliasChoices("is_hidden", "tileHidden"),
        description="Hidden from players until the GM shows it (the composer's placed-stamp tileHidden: a secret cellar's "
        "way down, a trap): set when the stamp is first imported; a re-import keeps its game state",
    )


class PinIn(PlainModel):
    """One of a map's pins, as the vault's `maps:` chart gives it (Cartography DnD, 2026-12-06: the
    pins never reached a scene): where it is as a fraction of the floor, what it is and what it opens.
    A transit leads to a place (entity_type "location", entity_id) and, for one of its other floors
    (the vault's SELF#L-n), that floor; the importer resolves the vault's names to ids."""

    x: float = Field(..., ge=0, le=1, description="Across the floor, 0 its left edge and 1 its right")
    y: float = Field(..., ge=0, le=1, description="Down the floor, 0 its top and 1 its bottom")
    kind: Optional[str] = Field(None, max_length=40, description="transit, journal, item…")
    label: Optional[str] = Field(None, max_length=500)
    entity_type: Optional[str] = Field(None, max_length=40, description="The wiki entity it opens (a transit's: location)")
    entity_id: Optional[str] = Field(None, max_length=100)
    floor: Optional[int] = Field(None, ge=0, le=99, description="A transit's floor of the place it leads to")
    is_hidden: bool = Field(False, description="The GM's only (a secret's pin)")


class UvttRequest(PlainModel):
    uvtt: dict[str, Any] = Field(description="A Universal VTT map's JSON (.uvtt / .dd2vtt); its embedded image is ignored")
    replace: bool = Field(True, description="Take off the scene's hand-placed and imported walls and lights first")


class UvttEnvelope(PlainModel):
    import_uvtt: UvttRequest


class LocationMapRequest(PlainModel):
    location_id: str = Field(description="The place (of a campaign or scenario) whose map this is")
    uvtt: Optional[dict[str, Any]] = Field(None, description="A Universal VTT map's JSON (.uvtt / .dd2vtt): its walls, doors, lights, size, grid and embedded art")
    image_base64: Optional[str] = Field(None, description="The map picture (PNG, JPEG, WebP or GIF) as base64 or a data: URL; else a UVTT's own")
    image_name: Optional[str] = Field(None, max_length=200, description="The picture's file name, as the vault has it")
    asset_id: Optional[str] = Field(
        None,
        description=(
            "A picture already uploaded (POST /v1/asset/upload, raw bytes up to 10 MB): the way to send a large map, "
            "whose base64 would exceed a request body's limit; used as the art over image_base64 and a UVTT's own"
        ),
    )
    name: Optional[str] = Field(None, max_length=200, description="The scene's name; none is the place's (\"<place> (level N)\" for a floor above 0)")
    grid_size: Optional[float] = Field(None, gt=0, description="Pixels a square for a plain picture; none is 100 (a UVTT says its own)")
    floor: int = Field(0, ge=0, le=99, description="Which floor of the place: 0 the one it opens on, then 1, 2… (each its own scene)")
    stamps: Optional[list[StampIn]] = Field(
        None, max_length=5000, description="The floor's stamps, live on the scene over a stamp-free picture; given, they replace the scene's stamps"
    )
    pins: Optional[list[PinIn]] = Field(
        None, max_length=500, description="The floor's pins (its notes); given, they replace the scene's imported pins (a hand-placed note stays)"
    )


class LocationMapEnvelope(PlainModel):
    map_location: LocationMapRequest


class LocationMapOut(PlainModel):
    scene_id: str
    floor: int = 0
    created: bool = Field(description="Whether the place's scene was made now (else the one it had was updated)")
    name: str
    width: int
    height: int
    grid_size: float
    background_url: Optional[str] = Field(None, description="The art the scene draws (an uploaded asset)")
    asset_id: Optional[str] = None
    walls: int = 0
    doors: int = 0
    lights: int = 0
    stamps: int = Field(0, description="The floor's stamps now live on the scene")
    pins: int = Field(0, description="The floor's imported pins now on the scene")


class UvttOut(PlainModel):
    scene_id: str
    level: Optional[str] = Field(None, description="The file's level name, e.g. Ground floor")
    width: int
    height: int
    grid_size: float
    walls: int
    doors: int
    lights: int
    removed: int = Field(description="Walls and lights taken off first")


def _summary(scene: Any) -> SceneSummary:
    return SceneSummary(
        id=scene.id,
        name=scene.name,
        campaign_id=scene.campaign_id,
        location_id=getattr(scene, "location_id", None),
        width=scene.width,
        height=scene.height,
        grid_size=float(scene.grid_size or DEFAULT_GRID_SIZE),
        floor=int(getattr(scene, "floor", None) or 0),
    )


def _cell(x: Any, y: Any, grid: float) -> tuple[int, int]:
    """The square a token whose top-left is (x, y) stands on, read at its centre: a top-left on a
    grid line that floating point puts a hair short of it (1852.95 on a 2048/21 grid floors to 18,
    not 19) is still on its own square (Zephyrex RPG, 2026-11-27: place_person put The Boy on
    Dingus's square because his square was counted as the one beside it)."""
    return (int((float(x or 0) + grid / 2) // grid), int((float(y or 0) + grid / 2) // grid))




def _most_common(values: list[str]) -> Optional[str]:
    """The value most often given, a tie going to the one given first; None for none."""
    if not values:
        return None
    counts: dict[str, int] = {}
    for value in values:
        counts[str(value)] = counts.get(str(value), 0) + 1
    return max(counts, key=lambda one: (counts[one], -values.index(one)))


def _campaign_gms(campaign: Any) -> set[str]:
    """A campaign's GM: its owner, or its creator for a campaign made without one."""
    if campaign is None:
        return set()
    owners = {str(owner) for owner in (campaign.user_id, getattr(campaign, "created_by_user_id", None)) if owner}
    # The instance's shared content (TEMPLATE's, or SYSTEM's from before that ruling) is tended by
    # the server: SYSTEM builds and rebuilds its maps (map_location, import_uvtt).
    if owners & {str(env("TEMPLATE_ID")), str(env("SYSTEM_ID"))}:
        owners.add(str(env("SYSTEM_ID")))
    return owners


def _controllers(model_registry: Any, person: Any) -> set[str]:
    """Who plays a character: the person's own player (user_id), and whoever holds a seat for them
    at a table (rpg_table's controller_id; a playthrough's copied pregens are played through seats)."""
    if person is None:
        return set()
    found = {str(person.user_id)} if getattr(person, "user_id", None) else set()
    try:
        from zephyrex.extensions.rpg_table.BLL_RPGTable import TableSeatManager  # type: ignore[import-not-found]
    except ImportError:
        return found
    seats = TableSeatManager.trusted(model_registry)
    for seat in seats.list(person_id=person.id):
        if getattr(seat, "controller_id", None):
            found.add(str(seat.controller_id))
    return found


def _not_found(model: str) -> HTTPException:
    return HTTPException(
        status_code=404, detail={"message": f"Request searched {model} and could not find the required record."}
    )


def _token(row: Any) -> Token:
    return Token(
        id=row.id,
        x=float(row.x or 0),
        y=float(row.y or 0),
        width=float(row.width or 1),
        height=float(row.height or 1),
        rotation=float(row.rotation or 0),
        sight_range=None if row.sight_range is None else float(row.sight_range),
        sight_angle=float(row.sight_angle if row.sight_angle is not None else FULL_CIRCLE),
        is_hidden=bool(row.is_hidden),
    )


def _wall(row: Any) -> Wall:
    return Wall(
        id=row.id,
        points=row.points or [],
        door_type=row.door_type or "none",
        door_state=row.door_state or "closed",
        sight_restriction=row.sight_restriction or "normal",
        direction=row.direction or "both",
        move_restriction=row.move_restriction or "normal",
    )


def _light(row: Any) -> Light:
    return Light(
        id=row.id,
        x=float(row.x or 0),
        y=float(row.y or 0),
        bright=float(row.bright or 0),
        dim=float(row.dim or 0),
        angle=float(row.angle if row.angle is not None else FULL_CIRCLE),
        rotation=float(row.rotation or 0),
        darkness=bool(row.darkness),
        walls=row.walls is not False,
        is_hidden=bool(row.is_hidden),
    )


class SceneManager(AbstractBLLManager, RouterMixin):
    """Scenes, and what a token perceives in one."""

    _model = SceneModel

    def _trusted(self, manager: type[Any]) -> Any:
        """A manager reading as the system, once the access rule has passed."""
        return manager.trusted(self.model_registry)

    def _get(self, manager: type[Any], record_id: str) -> Any | None:
        try:
            return self._trusted(manager).get(id=record_id)
        except HTTPException:
            return None

    def _lights_for(self, scene: Any, viewer: Any) -> list[Light]:
        """The scene's lights on the viewer's level (or on none), as perceive takes them."""
        level = getattr(viewer, "scene_level_id", None)
        rows = self._trusted(SceneLightManager).list(scene_id=scene.id)
        return [_light(row) for row in rows if row.scene_level_id is None or row.scene_level_id == level]

    def snapshot_for(self, scene_id: str, body: SnapshotRequest) -> SnapshotOut:
        scene = self._get(SceneManager, scene_id)
        viewer = self._get(SceneTokenManager, body.token_id)
        if scene is None or viewer is None or viewer.scene_id != scene.id:
            raise _not_found("SceneTokenModel")
        requester = str(self.requester.id)
        campaign = None if scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        person = None if viewer.person_id is None else self._get(PersonManager, viewer.person_id)
        gm = requester in _campaign_gms(campaign)
        player = requester in _controllers(self.model_registry, person)
        if not (gm or player):
            # The same answer as a scene or token that isn't there.
            raise _not_found("SceneTokenModel")
        rows = list(self._trusted(SceneTokenManager).list(scene_id=scene.id))
        walls = list(self._trusted(SceneWallManager).list(scene_id=scene.id))
        perceived = perceive(
            Scene(
                grid_size=float(scene.grid_size or DEFAULT_GRID_SIZE),
                grid_distance=float(scene.grid_distance or DEFAULT_GRID_DISTANCE),
                global_illumination=bool(scene.global_illumination),
                darkness_level=float(scene.darkness_level or 0),
            ),
            _token(viewer),
            [_token(row) for row in rows],
            [_wall(row) for row in walls],
            self._lights_for(scene, viewer),
        )
        by_id = {row.id: row for row in rows}
        walls_by_id = {row.id: row for row in walls}
        return SnapshotOut(
            scene_id=scene.id,
            viewer=viewer.id,
            lit=perceived.lit,
            units=scene.grid_units or "ft",
            seen=[
                SeenToken(
                    id=one["id"],
                    name=by_id[one["id"]].name,
                    person_id=by_id[one["id"]].person_id,
                    disposition=by_id[one["id"]].disposition,
                    distance=one["distance"],
                )
                for one in perceived.seen
            ],
            doors=[
                SeenDoor(
                    id=door,
                    door_type=walls_by_id[door].door_type,
                    door_state=walls_by_id[door].door_state,
                )
                for door in perceived.doors
            ],
        )

    def view_for(self, scene_id: str, body: ViewRequest) -> ViewOut:
        """What to draw of a scene for the requester, decided on the server (the scene view's data).

        The campaign's GM sees everything: every token (hidden ones flagged) and every wall and
        door. A player sees from one of their own tokens (the one named, or their first on the
        scene): their own tokens, and what that token perceives (perceive: sight, walls, light),
        with only the doors it sees. Hidden tokens and other walls never reach a player.
        """
        scene = self._get(SceneManager, scene_id)
        if scene is None:
            raise _not_found("SceneModel")
        requester = str(self.requester.id)
        campaign = None if scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        is_gm = requester in _campaign_gms(campaign)
        # The GM at a PC's seat (as_player) sees by a player's rules; only whose tokens they may view
        # from stays the GM's.
        gm = is_gm and not body.as_player
        rows = list(self._trusted(SceneTokenManager).list(scene_id=scene.id))
        walls = list(self._trusted(SceneWallManager).list(scene_id=scene.id))
        people: dict[str, Any] = {}

        pictures: dict[str, Optional[str]] = {}

        def plays(row: Any) -> bool:
            if row.person_id is None:
                return False
            if row.person_id not in people:
                person = self._get(PersonManager, row.person_id)
                people[row.person_id] = _controllers(self.model_registry, person)
                pictures[row.person_id] = getattr(person, "picture_url", None) if person is not None else None
            return requester in people[row.person_id]

        mine = {row.id for row in rows if plays(row)}
        pictures.update(self._portraits(campaign, sorted({row.person_id for row in rows if row.person_id})))
        viewer = None
        if body.token_id is not None:
            viewer = next((row for row in rows if row.id == body.token_id), None)
            if viewer is None or not (is_gm or viewer.id in mine):
                raise _not_found("SceneTokenModel")
        elif not gm:
            viewer = next((row for row in rows if row.id in mine), None)
            if viewer is None:
                # A player of the campaign with no token here sees the map and nothing on it; anyone
                # else gets the same answer as a scene that isn't there.
                if campaign is None or not (is_gm or self._is_member(campaign)):
                    raise _not_found("SceneModel")
                return ViewOut(**self._empty_view(scene))

        def drawn(row: Any) -> ViewToken:
            return ViewToken(
                id=row.id,
                name=row.name,
                person_id=row.person_id,
                disposition=row.disposition,
                x=float(row.x or 0),
                y=float(row.y or 0),
                width=float(row.width or 1),
                height=float(row.height or 1),
                rotation=float(row.rotation or 0),
                is_hidden=bool(row.is_hidden),
                mine=row.id in mine,
                picture_url=pictures.get(row.person_id) if row.person_id else None,
            )

        def wall(row: Any) -> ViewWall:
            return ViewWall(id=row.id, points=row.points or [], door_type=row.door_type, door_state=row.door_state)

        lit = True
        memory: Optional[ExploredOut] = None
        if viewer is None:
            tokens, shown = [drawn(row) for row in rows], [wall(row) for row in walls]
        else:
            sight = Scene(
                grid_size=float(scene.grid_size or DEFAULT_GRID_SIZE),
                grid_distance=float(scene.grid_distance or DEFAULT_GRID_DISTANCE),
                global_illumination=bool(scene.global_illumination),
                darkness_level=float(scene.darkness_level or 0),
            )
            lights = self._lights_for(scene, viewer)
            perceived = perceive(sight, _token(viewer), [_token(row) for row in rows], [_wall(row) for row in walls], lights)
            lit = perceived.lit
            if not gm:
                memory = self._remember(scene, viewer, sight, walls, lights)
            seen = {one["id"] for one in perceived.seen} | mine | {viewer.id}
            hidden_ok = gm
            tokens = [drawn(row) for row in rows if row.id in seen and (hidden_ok or not row.is_hidden or row.id in mine)]
            doors = set(perceived.doors)
            shown = [wall(row) for row in walls if row.id in doors] if not gm else [wall(row) for row in walls]
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        tiles = self._tiles_of(scene, gm)
        items = self._items_on(scene, {_cell(one.x, one.y, grid) for one in tokens}, tiles)
        return ViewOut(
            scene_id=scene.id,
            name=scene.name,
            width=scene.width,
            height=scene.height,
            grid_size=float(scene.grid_size or DEFAULT_GRID_SIZE),
            grid_distance=float(scene.grid_distance or DEFAULT_GRID_DISTANCE),
            grid_units=scene.grid_units or "ft",
            background_color=scene.background_color,
            gm=gm,
            viewer=None if viewer is None else viewer.id,
            lit=lit,
            tokens=tokens,
            walls=shown,
            background_url=self._drawn_background(scene),
            items=items,
            tiles=tiles,
            explored=memory,
        )

    def _grid_of(self, scene: Any) -> tuple[int, int]:
        """A scene's grid in whole cells (columns, rows); (0, 0) for a scene with no size."""
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        if not scene.width or not scene.height or grid <= 0:
            return (0, 0)
        return (math.ceil(float(scene.width) / grid), math.ceil(float(scene.height) / grid))

    def _remember(self, scene: Any, viewer: Any, sight: Scene, walls: list[Any], lights: list[Light]) -> Optional[ExploredOut]:
        """Fog memory (#202): the cells the viewer's character sees now, added to what it has seen on
        this scene's level before (its ScenePerceived row, written as the system), and the whole of it.
        None for a token that stands for no character, or a scene with no size."""
        if viewer.person_id is None:
            return None
        columns, rows = self._grid_of(scene)
        if columns == 0 or rows == 0:
            return None
        level = getattr(viewer, "scene_level_id", None)
        memories = self._trusted(ScenePerceivedManager)
        row = next(
            (one for one in memories.list(scene_id=scene.id, person_id=viewer.person_id) if one.scene_level_id == level),
            None,
        )
        same = row is not None and row.grid_columns == columns and row.grid_rows == rows
        before = Fog.loaded(row.cells if same else None, columns, rows)
        seeing = explored(sight, _token(viewer), [_wall(one) for one in walls], lights, columns, rows)
        now = Fog.marked(bytearray(before), columns, seeing)
        if row is None:
            memories.create(
                scene_id=scene.id, scene_level_id=level, person_id=viewer.person_id,
                grid_columns=columns, grid_rows=rows, cells=Fog.stored(now),
            )
        elif now != before or not same:
            memories.update(id=row.id, grid_columns=columns, grid_rows=rows, cells=Fog.stored(now))
        return ExploredOut(
            columns=columns, rows=rows, cells=Fog.wire(now), visible=Fog.wire(Fog.marked(Fog.empty(columns, rows), columns, seeing))
        )

    def _forget(self, scene_id: str, person_id: Optional[str] = None) -> int:
        """Soft-delete a scene's fog memory (one character's, or everyone's), one statement; how many."""
        from sqlalchemy import func, update

        table = ScenePerceivedManager(requester_id=env("ROOT_ID"), model_registry=self.model_registry).DB.__table__
        where = (table.c.scene_id == scene_id) & table.c.deleted_at.is_(None)
        if person_id is not None:
            where = where & (table.c.person_id == person_id)
        session = self.model_registry.DB.session()
        try:
            result = session.execute(
                update(table).where(where).values(deleted_at=func.now(), deleted_by_user_id=str(self.requester.id))
            )
            session.commit()
            removed = int(result.rowcount or 0)
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        try:
            from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run, get_entity_cache

            cache = get_entity_cache()
            if cache is not None:
                _cache_sync_run(cache.invalidate_table(table.name))
        except Exception:  # noqa: BLE001 - a stale cache entry expires; the rows are right
            pass
        return removed

    def reset_fog_for(self, scene_id: str, body: ResetFogRequest) -> ResetFogOut:
        """The GM resets fog memory on a scene: one character's, or everyone's. The campaign's GM only;
        anyone else gets the same 404 as a scene that isn't there."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        return ResetFogOut(scene_id=scene.id, removed=self._forget(scene.id, body.person_id))

    def _portraits(self, campaign: Any, person_ids: list[str]) -> dict[str, Optional[str]]:
        """Each person's portrait as the wiki gives it (world_entities_by_id: their picture link,
        else their newest upload), read as the campaign's owner so a player sees the cast's faces
        too; an upload is handed out as this scene module's portrait route (_drawn_portrait).
        Someone it doesn't return keeps their link. Nothing where the wiki's ability isn't loaded."""
        by_id = loaded_ability(self.model_registry, "rpg_core", "world_entities_by_id")
        if by_id is None or not person_ids:
            return {}
        reader = str(self.requester.id) if campaign is None else str(campaign.user_id or campaign.created_by_user_id)
        found = by_id(self.model_registry, reader, person_ids).get("world_entities") or []
        gm = str(self.requester.id) in self._gms_of(campaign)
        return {
            str(one["id"]): self._drawn_portrait(str(one["id"]), one.get("picture"))
            for one in found
            if one.get("kind") == "person" and one.get("picture") and (gm or not one.get("gm_only"))
        }

    @staticmethod
    def _drawn_portrait(person_id: str, picture: Optional[str]) -> Optional[str]:
        """A portrait's address to draw from: an upload is served by the portrait route, which lets
        the campaign's players load it (the asset's own route serves only those who can view its
        record, and players can't view the GM's people); a link elsewhere is as it is."""
        if picture and ASSET_PATH.fullmatch(picture):
            return f"/v1/scene/portrait/{person_id}"
        return picture

    async def portrait_for(self, person_id: str) -> Response:
        """A campaign person's uploaded portrait, for the campaign's GM and players: the upload the
        wiki names as their picture, read as the system once membership is checked. A portrait by
        link, none, or a GM-only person (to a player) has nothing here (404)."""
        from zephyrex.extensions.cloud.EXT_Cloud import EXT_Cloud  # type: ignore[import-not-found]

        asset = await call_off_loop(self._portrait_asset, person_id)
        content = await EXT_Cloud.download_file(asset.provider, asset.path)
        return Response(
            content=content,
            media_type=asset.content_type,
            headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    def _portrait_asset(self, person_id: str) -> Any:
        """portrait_for's asset: membership checked, the wiki's picture for the person, read as the system; 404 otherwise."""
        person = self._get(PersonManager, person_id)
        campaign_id = None if person is None else getattr(person, "campaign_id", None)
        campaign = None if campaign_id is None else self._get(CampaignManager, campaign_id)
        if person is None or campaign is None or not self._is_member(campaign):
            raise _not_found("PersonModel")
        by_id = loaded_ability(self.model_registry, "rpg_core", "world_entities_by_id")
        owner = str(campaign.user_id or campaign.created_by_user_id)
        found = [] if by_id is None else by_id(self.model_registry, owner, [person_id]).get("world_entities") or []
        entity = next((one for one in found if str(one.get("id")) == person_id), None)
        gm = str(self.requester.id) in self._gms_of(campaign)
        match = None if entity is None or (entity.get("gm_only") and not gm) else ASSET_PATH.fullmatch(entity.get("picture") or "")
        if match is None:
            raise _not_found("PersonModel")
        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager  # type: ignore[import-not-found]

        try:
            return AssetManager(requester_id=env("SYSTEM_ID"), model_registry=self.model_registry).get(id=match.group(1))
        except HTTPException:
            raise _not_found("PersonModel") from None

    def import_uvtt_for(self, scene_id: str, body: UvttRequest) -> UvttOut:
        """A Universal VTT map's walls, doors and lights onto a scene (rpg_scene.Uvtt), which takes
        the map's size and grid: the picture alone isn't a scene (Cartography's exports, Dungeondraft).
        Replacing takes off the walls and lights no feature made (hand-placed or imported) first; a
        feature's own records stay. Made as the requester, the campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        try:
            found = read_uvtt(body.uvtt, float(scene.grid_distance or DEFAULT_GRID_DISTANCE))
        except (UvttError, TypeError, ValueError) as error:
            raise HTTPException(status_code=422, detail={"message": f"Not a Universal VTT map this reads: {error}"}) from error
        mine = lambda manager: manager(requester_id=str(self.requester.id), model_registry=self.model_registry)  # noqa: E731
        removed = 0
        if body.replace:
            # One statement per table (Zephyrex RPG's find on dev: a 1,551-part re-import deleted row by
            # row, a new manager each, and stalled the worker's event loop for seconds).
            removed = self._clear_unfeatured(scene.id, (SceneWallManager, SceneLightManager))
        # New walls are a new map: what the characters remember of the old one goes (#202).
        self._forget(scene.id)
        self._trusted(SceneManager).update(id=scene.id, width=found.width, height=found.height, grid_size=found.grid_size)
        made = [{"scene_id": scene.id, "points": points} for points in found.walls]
        made += [
            {"scene_id": scene.id, "points": door["points"], "door_type": "door", "door_state": door["door_state"]}
            for door in found.doors
        ]
        if made:
            mine(SceneWallManager).create(entities=made)
        if found.lights:
            mine(SceneLightManager).create(entities=[{"scene_id": scene.id, **light} for light in found.lights])
        return UvttOut(
            scene_id=scene.id,
            level=found.level,
            width=found.width,
            height=found.height,
            grid_size=found.grid_size,
            walls=len(found.walls),
            doors=len(found.doors),
            lights=len(found.lights),
            removed=removed,
        )

    def set_pins_for(self, scene_id: str, pins: list[PinIn]) -> dict[str, Any]:
        """A map's pins onto its scene as its notes, in scene pixels: each matched by its place in the
        map's pins (pin:index), so a re-import moves and re-labels it in place; the scene's imported
        pins the new set no longer has go (a hand-placed note, with no key, stays). The campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        notes = self._trusted(SceneNoteManager)
        existing = {row.key: row for row in notes.list(scene_id=scene.id) if row.key}
        width, height = float(scene.width or 0), float(scene.height or 0)
        made, moved, kept = [], 0, set()
        for index, one in enumerate(pins):
            key = f"pin:{index}"
            kept.add(key)
            values = {
                "key": key, "x": one.x * width, "y": one.y * height, "text": one.label, "icon": one.kind, "kind": one.kind,
                "entity_type": one.entity_type, "entity_id": one.entity_id, "floor": one.floor, "is_hidden": one.is_hidden,
            }
            row = existing.get(key)
            if row is None:
                made.append({"scene_id": scene.id, **{name: value for name, value in values.items() if value is not None}})
            else:
                notes.update(id=row.id, **values)
                moved += 1
        if made:
            SceneNoteManager(requester_id=str(self.requester.id), model_registry=self.model_registry).create(entities=made)
        removed = 0
        for key, row in existing.items():
            if key not in kept:
                notes.delete(id=row.id)
                removed += 1
        return {"scene_id": scene.id, "made": len(made), "updated": moved, "removed": removed}

    def set_stamps_for(self, scene_id: str, stamps: list[StampIn], replace: bool = True) -> dict[str, Any]:
        """A map's stamps onto its scene, live (the operator, 2026-12-03): each stamp a tile, matched
        by its features id so a re-import moves and re-arts it in place and keeps its game state
        (state, hidden); a new one starts hidden when the features say so (tileHidden); ``replace`` takes off the scene's imported stamps the new set no longer has
        (a hand-placed tile, with no id, stays). The campaign's GM only."""
        from zephyrex.extensions.rpg_scene.Stamps import is_surface, safe_path

        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        for one in stamps:
            arts = [(one.pack, one.path)] + [(art.pack, art.path) for art in (one.states or {}).values() if art]
            if any(not safe_path(path) for _, path in arts):
                raise HTTPException(status_code=422, detail={"message": f"Not a path under a stamp pack: {one.path!r}"})
        existing = {row.key: row for row in self._trusted(SceneTileManager).list(scene_id=scene.id) if row.key}
        fields = lambda one, index: {  # noqa: E731
            "key": one.id or f"stamp:{index}", "name": one.name, "pack": one.pack, "path": one.path,
            "x": one.x, "y": one.y, "width": one.width, "height": one.height, "rotation": one.rotation,
            "mirror_x": one.mirror, "sort": one.sort, "surface": is_surface(one.name),
            "states": None if one.states is None else json.dumps({key: (art.model_dump() if art else None) for key, art in one.states.items()}),
        }
        made, moved, kept = [], 0, set()
        for index, one in enumerate(stamps):
            values = fields(one, index)
            kept.add(values["key"])
            row = existing.get(values["key"])
            if row is None:
                made.append(
                    {"scene_id": scene.id, **{key: value for key, value in values.items() if value is not None}, "is_hidden": one.is_hidden}
                )
            else:
                self._trusted(SceneTileManager).update(id=row.id, **values)
                moved += 1
        if made:
            SceneTileManager(requester_id=str(self.requester.id), model_registry=self.model_registry).create(entities=made)
        removed = 0
        if replace:
            for key, row in existing.items():
                if key not in kept:
                    self._trusted(SceneTileManager).delete(id=row.id)
                    removed += 1
        return {"scene_id": scene.id, "made": len(made), "updated": moved, "removed": removed}

    def stamps_for(self, scene_id: str) -> list[StampStateOut]:
        """Every stamp on a scene with its state, the states its art names, and whether it's hidden or
        gone (its state's art is none): the GM's list to change them by, gone ones included, which the
        drawn view leaves out. The campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        found = []
        for row in self._trusted(SceneTileManager).list(scene_id=scene.id):
            try:
                states = json.loads(row.states) if row.states else {}
            except ValueError:
                states = {}
            found.append(
                StampStateOut(
                    id=row.id, key=row.key, name=row.name, state=row.state or None, states=sorted(states),
                    gone=bool(row.state) and row.state in states and not states[row.state], is_hidden=bool(row.is_hidden),
                )
            )
        found.sort(key=lambda one: ((one.name or "").casefold(), one.id))
        return found

    def set_stamp_for(
        self,
        scene_id: str,
        stamp: str,
        state: Optional[str] = None,
        is_hidden: Optional[bool] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        rotation: Optional[float] = None,
    ) -> dict[str, Any]:
        """One stamp changed by what happened in play: its state (one its art names, or "" for as
        placed), hidden or shown, moved or turned. ``stamp`` is its id, its features id, or its name
        when only one stamp has it. The campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        rows = self._trusted(SceneTileManager).list(scene_id=scene.id)
        found = [row for row in rows if stamp in (row.id, row.key)] or [row for row in rows if (row.name or "").casefold() == stamp.casefold()]
        if not found:
            raise _not_found("SceneTileModel")
        if len(found) > 1:
            raise HTTPException(
                status_code=409, detail={"message": f"{len(found)} stamps are named {stamp!r}: name one by its id", "ids": [row.id for row in found][:50]}
            )
        row = found[0]
        states = json.loads(row.states) if row.states else {}
        values: dict[str, Any] = {}
        if state is not None:
            if state and state not in states:
                raise HTTPException(
                    status_code=422, detail={"message": f"{row.name or 'This stamp'} has no state {state!r}", "states": sorted(states)}
                )
            # "" (as placed) is kept as itself: an update takes a None as "leave it".
            values["state"] = state
        for key, value in (("is_hidden", is_hidden), ("x", x), ("y", y), ("rotation", rotation)):
            if value is not None:
                values[key] = value
        if values:
            row = self._trusted(SceneTileManager).update(id=row.id, **values)
        return {
            "id": row.id, "key": row.key, "name": row.name, "state": row.state or None, "states": sorted(states),
            "is_hidden": bool(row.is_hidden), "x": float(row.x or 0), "y": float(row.y or 0), "rotation": float(row.rotation or 0),
        }

    def _clear_unfeatured(self, scene_id: str, managers: tuple[type[Any], ...]) -> int:
        """Soft-delete a scene's walls and lights that no feature made (hand-placed or imported), one
        statement per table; how many."""
        from sqlalchemy import func, update

        removed = 0
        session = self.model_registry.DB.session()
        touched: list[str] = []
        try:
            for manager in managers:
                table = manager(requester_id=env("ROOT_ID"), model_registry=self.model_registry).DB.__table__
                where = (table.c.scene_id == scene_id) & table.c.scene_feature_id.is_(None) & table.c.deleted_at.is_(None)
                values: dict[str, Any] = {"deleted_at": func.now()}
                if "deleted_by_user_id" in table.c:
                    values["deleted_by_user_id"] = str(self.requester.id)
                result = session.execute(update(table).where(where).values(**values))
                removed += int(result.rowcount or 0)
                touched.append(table.name)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        try:
            from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run, get_entity_cache

            cache = get_entity_cache()
            for name in touched if cache is not None else []:
                _cache_sync_run(cache.invalidate_table(name))
        except Exception:  # noqa: BLE001 - a stale cache entry expires; the rows are right
            pass
        return removed

    async def map_location_for(self, body: LocationMapRequest) -> LocationMapOut:
        """A place's map made into its scene (the operator, 2026-11-25: a vault's location maps never
        became scenes): the campaign's (a scenario's) scene bound to the place, made if it has none,
        takes a Universal VTT file's walls, doors, lights, size and grid, and the map picture (the
        one given, else the UVTT's own) as its background: uploaded as the GM's asset and attached
        to the place as its map. A plain picture takes its own size, at ``grid_size`` (100) a square.
        Again with the same file it updates the same scene; the same picture is uploaded once. A
        start copies the scene (copy_scenes), so a playthrough opens on it. The campaign's GM only."""
        location, campaign = await call_off_loop(self._map_place, body)
        uploaded = await self._uploaded_map(body.asset_id) if body.asset_id else None
        made = await call_off_loop(self._map_scene, body, location, campaign, uploaded)
        art, shape = made["art"], made["shape"]
        if made["asset_id"] is None and art and shape:
            made["asset_id"] = await self._stored_map(art, shape[0], body.image_name or f"{location.name or 'map'}", location.id)
            background = f"/v1/asset/{made['asset_id']}/content"
            await call_off_loop(lambda: self._trusted(SceneManager).update(id=made["scene"].id, background_url=background))
        return await call_off_loop(self._map_out, body, campaign, made)

    def _map_place(self, body: LocationMapRequest) -> tuple[Any, Any]:
        """map_location_for's place and campaign, for its GM; a 404 for anyone else, a 422 for nothing to map."""
        location = self._get(LocationManager, body.location_id)
        campaign_id = None if location is None else getattr(location, "campaign_id", None)
        campaign = None if campaign_id is None else self._get(CampaignManager, campaign_id)
        if location is None or campaign is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("LocationModel")
        if body.uvtt is None and not body.image_base64 and not body.asset_id:
            raise HTTPException(status_code=422, detail={"message": "Give a Universal VTT file, a picture, or both"})
        return location, campaign

    def _map_scene(self, body: LocationMapRequest, location: Any, campaign: Any, uploaded: Optional[bytes]) -> dict[str, Any]:
        """map_location_for's synchronous work on a worker thread: the picture read, the floor's scene
        found or made, the UVTT's walls, the stamps and pins, and an uploaded picture attached. The art
        still to store (no asset_id yet) is left for the caller, which awaits the cloud."""
        try:
            if uploaded is not None:
                art, shape = None, picture(uploaded)
            else:
                art = decoded(body.image_base64) if body.image_base64 else (uvtt_picture(body.uvtt) if body.uvtt is not None else None)
                shape = picture(art) if art else None
        except MapError as error:
            raise HTTPException(status_code=422, detail={"message": f"Not a map picture this reads: {error}"}) from error
        gm = str(self.requester.id)
        scenes = sorted(
            (
                one for one in self._trusted(SceneManager).list(campaign_id=campaign.id)
                if getattr(one, "location_id", None) == location.id and int(getattr(one, "floor", None) or 0) == body.floor
            ),
            key=lambda one: one.created_at.timestamp() if one.created_at else 0,
        )
        created = not scenes
        if created:
            width, height = (shape[1], shape[2]) if shape else (2000, 1500)
            place = location.name or "Map"
            scene = SceneManager(requester_id=gm, model_registry=self.model_registry).create(
                name=body.name or (place if body.floor == 0 else f"{place} (level {body.floor})"), campaign_id=campaign.id, location_id=location.id,
                width=width, height=height, grid_size=body.grid_size or DEFAULT_GRID_SIZE, floor=body.floor,
            )
        else:
            scene = scenes[0]
            if body.name and body.name != scene.name:
                scene = self._trusted(SceneManager).update(id=scene.id, name=body.name)
        counts = {"walls": 0, "doors": 0, "lights": 0}
        if body.uvtt is not None:
            imported = self.import_uvtt_for(scene.id, UvttRequest(uvtt=body.uvtt, replace=True))
            counts = {"walls": imported.walls, "doors": imported.doors, "lights": imported.lights}
        elif shape is not None:
            self._trusted(SceneManager).update(id=scene.id, width=shape[1], height=shape[2], grid_size=body.grid_size or scene.grid_size or DEFAULT_GRID_SIZE)
        if body.stamps is not None:
            self.set_stamps_for(scene.id, body.stamps, True)
            counts["stamps"] = len(body.stamps)
        if body.pins is not None:
            self.set_pins_for(scene.id, body.pins)
            counts["pins"] = len(body.pins)
        asset_id = None
        if uploaded is not None and body.asset_id:
            # The same picture already the place's map (a re-import uploads it again): that one is kept
            # and the new copy deleted, so a re-run leaves no unused uploads behind.
            asset_id = self._same_map(str(body.asset_id), uploaded, location.id)
            self._attach_map(asset_id, location.id)
            self._trusted(SceneManager).update(id=scene.id, background_url=f"/v1/asset/{asset_id}/content")
        return {"art": art, "shape": shape, "scene": scene, "created": created, "counts": counts, "asset_id": asset_id}

    def _map_out(self, body: LocationMapRequest, campaign: Any, made: dict[str, Any]) -> LocationMapOut:
        """map_location_for's answer: a template's scene and art kept shared, the scene read again."""
        scene, asset_id = made["scene"], made["asset_id"]
        if str(getattr(campaign, "created_by_user_id", None) or "") == str(env("TEMPLATE_ID")):
            self._keep_shared(scene.id, asset_id)
        scene = self._get(SceneManager, scene.id) or scene
        return LocationMapOut(
            scene_id=scene.id, floor=body.floor, created=made["created"], name=scene.name or "", width=int(scene.width or 0), height=int(scene.height or 0),
            grid_size=float(scene.grid_size or DEFAULT_GRID_SIZE), background_url=self._drawn_background(scene), asset_id=asset_id, **made["counts"],
        )

    async def _uploaded_map(self, asset_id: str) -> bytes:
        """An uploaded picture's bytes (the requester's own upload, or one they can see), for its size."""
        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager  # type: ignore[import-not-found]
        from zephyrex.extensions.cloud.EXT_Cloud import EXT_Cloud  # type: ignore[import-not-found]

        try:
            asset = await call_off_loop(
                lambda: AssetManager(requester_id=str(self.requester.id), model_registry=self.model_registry).get(id=asset_id)
            )
        except HTTPException:
            raise HTTPException(status_code=422, detail={"message": "No uploaded picture by that id is yours to use"}) from None
        if not str(asset.content_type or "").startswith("image/"):
            raise HTTPException(status_code=422, detail={"message": "That upload isn't a picture"})
        return bytes(await EXT_Cloud.download_file(asset.provider, asset.path))

    def _same_map(self, asset_id: str, art: bytes, location_id: str) -> str:
        """The place's map asset with these bytes (sha256) when it has one other than ``asset_id``,
        which is then deleted (the requester's own upload); else ``asset_id``."""
        import hashlib

        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager, AttachmentManager  # type: ignore[import-not-found]

        digest = hashlib.sha256(art).hexdigest()
        for link in self._trusted(AttachmentManager).list(target_entity_type="location", target_entity_id=location_id):
            if getattr(link, "role", None) != "map" or getattr(link, "deleted_at", None) or str(link.asset_id) == asset_id:
                continue
            try:
                held = self._trusted(AssetManager).get(id=link.asset_id)
            except HTTPException:
                continue
            if getattr(held, "deleted_at", None) or held.sha256 != digest:
                continue
            try:
                AssetManager(requester_id=str(self.requester.id), model_registry=self.model_registry).delete(id=asset_id)
            except HTTPException:
                pass  # not the requester's to delete: left as it is
            return str(held.id)
        return asset_id

    def _attach_map(self, asset_id: str, location_id: str) -> None:
        """An uploaded picture attached to its place as the place's map, once."""
        from zephyrex.extensions.attachments.BLL_Attachments import AttachmentManager  # type: ignore[import-not-found]

        held = self._trusted(AttachmentManager).list(target_entity_type="location", target_entity_id=location_id)
        if any(str(link.asset_id) == asset_id and getattr(link, "role", None) == "map" and not getattr(link, "deleted_at", None) for link in held):
            return
        AttachmentManager(requester_id=str(self.requester.id), model_registry=self.model_registry).create(
            asset_id=asset_id, target_entity_type="location", target_entity_id=location_id, role="map"
        )

    def _keep_shared(self, scene_id: str, asset_id: Optional[str]) -> None:
        """A shared scenario's map (TEMPLATE's) kept as TEMPLATE's: the scene, everything on it and its
        art, written by SYSTEM, re-owned in place, so every account reads and copies them and only
        ROOT or SYSTEM changes them (the operator, 2026-11-25)."""
        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager, AttachmentManager  # type: ignore[import-not-found]

        template = str(env("TEMPLATE_ID"))
        session = self.model_registry.DB.session()
        try:
            def own(manager: type[Any], **where: Any) -> None:
                table = manager(requester_id=env("ROOT_ID"), model_registry=self.model_registry).DB.__table__
                condition = None
                for name, value in where.items():
                    clause = table.c[name].in_(value) if isinstance(value, list) else table.c[name] == value
                    condition = clause if condition is None else condition & clause
                session.execute(table.update().where(condition).values(created_by_user_id=template))

            own(SceneManager, id=scene_id)
            for part in (SceneLevelManager, SceneFeatureManager, SceneWallManager, SceneLightManager,
                         SceneTileManager, SceneNoteManager, SceneRegionManager, SceneTokenManager):
                own(part, scene_id=scene_id)
            if asset_id:
                own(AssetManager, id=asset_id)
                own(AttachmentManager, asset_id=asset_id)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    async def _stored_map(self, art: bytes, content_type: str, name: str, location_id: str) -> str:
        """The picture as the GM's asset, attached to the place as its map: the one already attached
        with the same bytes (sha256) when there is one, so importing again uploads nothing."""
        import hashlib
        import uuid

        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager, AttachmentManager  # type: ignore[import-not-found]
        from zephyrex.extensions.cloud.EXT_Cloud import EXT_Cloud  # type: ignore[import-not-found]

        gm = str(self.requester.id)
        digest = hashlib.sha256(art).hexdigest()

        def held() -> Optional[str]:
            for link in self._trusted(AttachmentManager).list(target_entity_type="location", target_entity_id=location_id):
                if getattr(link, "role", None) != "map" or getattr(link, "deleted_at", None):
                    continue
                try:
                    one = self._trusted(AssetManager).get(id=link.asset_id)
                except HTTPException:
                    continue
                if one.sha256 == digest:
                    return str(one.id)
            return None

        def keep(stored: dict[str, Any], path: str) -> str:
            asset = AssetManager(requester_id=gm, model_registry=self.model_registry).create(
                name=name[:200], content_type=content_type, size=len(art), sha256=digest,
                provider=str(stored["provider"]), path=str(stored.get("path", path)),
            )
            AttachmentManager(requester_id=gm, model_registry=self.model_registry).create(
                asset_id=asset.id, target_entity_type="location", target_entity_id=location_id, role="map"
            )
            return str(asset.id)

        found = await call_off_loop(held)
        if found is not None:
            return found
        path = f"attachments/{gm}/{uuid.uuid4().hex}"
        stored = await EXT_Cloud.upload_file(path=path, content=art)
        return str(await call_off_loop(keep, stored, path))

    def _summarize(self, scene: Any) -> SceneSummary:
        """A scene's summary with what its map draws under the grid (_background_of)."""
        summary = _summary(scene)
        summary.background_url = self._background_of(scene)
        return summary

    def set_background_for(self, scene_id: str, background_url: Optional[str]) -> SceneSummary:
        """Set (or, with None, clear) a scene's own map picture: a generated battlemap's link. The
        campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        if background_url is not None and len(background_url) > 2000:
            raise HTTPException(status_code=422, detail={"message": "That link is longer than 2000 characters"})
        return self._summarize(self._trusted(SceneManager).update(id=scene.id, background_url=background_url))

    def _background_of(self, scene: Any) -> Optional[str]:
        """What to draw under the grid: the scene's own map picture (background_url: battlemap art the
        GM set or rpg-ai generated), else nothing (the grid on its ground). Never its place's wiki
        picture: that's an illustration (a ship's mast), not a top-down map (the operator, 2026-11-22)."""
        return str(scene.background_url) if getattr(scene, "background_url", None) else None

    def _drawn_background(self, scene: Any) -> Optional[str]:
        """The map art's address to draw from: an uploaded picture (/v1/asset/{id}/content) is served
        by the scene's own background route, which lets the campaign's players load it (the asset's
        own route serves only its uploader and viewers of a record it's attached to, and players
        can't view the GM's rows); a link elsewhere is drawn as it is."""
        stored = self._background_of(scene)
        if stored and ASSET_PATH.fullmatch(stored):
            return f"/v1/scene/{scene.id}/background"
        return stored

    async def background_for(self, scene_id: str) -> Response:
        """A scene's uploaded map art, for its campaign's GM and players: the asset its background
        names, read as the system once membership is checked. A scene whose art is a link elsewhere,
        or has none, has nothing here (404), as does anyone outside the campaign."""
        from zephyrex.extensions.cloud.EXT_Cloud import EXT_Cloud  # type: ignore[import-not-found]

        asset = await call_off_loop(self._background_asset, scene_id)
        content = await EXT_Cloud.download_file(asset.provider, asset.path)
        return Response(
            content=content,
            media_type=asset.content_type,
            headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )

    def _background_asset(self, scene_id: str) -> Any:
        """background_for's asset, read as the system once membership is checked; 404 otherwise."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or campaign is None or not self._is_member(campaign):
            raise _not_found("SceneModel")
        found = ASSET_PATH.fullmatch(self._background_of(scene) or "")
        if found is None:
            raise _not_found("SceneModel")
        from zephyrex.extensions.attachments.BLL_Attachments import AssetManager  # type: ignore[import-not-found]

        try:
            return AssetManager(requester_id=env("SYSTEM_ID"), model_registry=self.model_registry).get(id=found.group(1))
        except HTTPException:
            raise _not_found("SceneModel") from None

    def _tiles_of(self, scene: Any, gm: bool) -> list[ViewTile]:
        """The scene's stamps as drawn, in depth order: each with its art for its state now (a state
        whose art is null is gone, not drawn); hidden ones to the GM only; one with no art left out."""
        from zephyrex.extensions.rpg_scene.Stamps import stamp_url

        drawn: list[ViewTile] = []
        for row in self._trusted(SceneTileManager).list(scene_id=scene.id):
            if row.is_hidden and not gm:
                continue
            pack, path = row.pack, row.path
            if row.state:
                try:
                    states = json.loads(row.states) if row.states else {}
                except ValueError:
                    states = {}
                if row.state in states:
                    art = states[row.state]
                    if not art:
                        continue
                    pack, path = art.get("pack"), art.get("path")
            url = stamp_url(pack, path)
            placed = stamp_url(row.pack, row.path)
            if url is None:
                continue
            drawn.append(
                ViewTile(
                    id=row.id, key=row.key, name=row.name, url=url, fallback_url=placed if placed != url else None,
                    x=float(row.x or 0), y=float(row.y or 0),
                    width=float(row.width or 1), height=float(row.height or 1), rotation=float(row.rotation or 0),
                    mirror_x=bool(row.mirror_x), mirror_y=bool(row.mirror_y), alpha=float(1.0 if row.alpha is None else row.alpha),
                    sort=int(row.sort or 0), state=row.state or None, surface=bool(row.surface), is_hidden=bool(row.is_hidden),
                )
            )
        drawn.sort(key=lambda one: (one.sort, one.id))
        return drawn

    def _items_on(
        self, scene: Any, taken: set[tuple[int, int]], tiles: Optional[list[ViewTile]] = None, area_piles: bool = False
    ) -> list[ViewItem]:
        """What lies on this scene: the wiki's item instances with no owner at the scene's place or a
        place one of its regions shows (the operator, 2026-11-26: "I haven't seen any loot
        functionality at all"), each at its recorded spot (a fallen body's things, where it fell),
        else on a free square by its place (the region's centre, else the scene's entry). On an area
        map (a town, a district) only what has a spot of its own unless ``area_piles`` (the operator,
        2026-12-08: "why is there a blob that says '15 things'"): a place's things are drawn on its
        own map."""
        try:
            from zephyrex.extensions.world_inventory.BLL_WorldInventory import ItemInstanceManager, ItemManager  # type: ignore[import-not-found]
        except ImportError:
            return []
        places: dict[str, tuple[float, float]] = {}
        if getattr(scene, "location_id", None):
            places[str(scene.location_id)] = self._arrival_point(scene)
        for region in self._trusted(SceneRegionManager).list(scene_id=scene.id):
            boxes = [box for box in (shape_box(shape) for shape in region.shapes or []) if box]
            if getattr(region, "location_id", None) and boxes:
                left, top, right, bottom = boxes[0]
                places.setdefault(str(region.location_id), ((left + right) / 2, (top + bottom) / 2))
        if not places:
            return []
        from zephyrex.extensions.rpg_scene.WikiItems import wiki_items

        # (instance id, item id, name, quantity, place): the wiki's items_at (what lies there, nobody
        # carrying it), else, on a wiki without it, its instances there that no one owns.
        lying: list[tuple[str, Optional[str], str, int, str]] = []
        names: dict[str, str] = {}
        for place in places:
            answer = wiki_items(self.model_registry, "items_at", env("SYSTEM_ID"), location_id=place)
            if answer is not None:
                lying.extend(
                    (str(one["item_instance_id"]), one.get("item_id"), str(one.get("name") or "Something"), int(one.get("quantity") or 1), place)
                    for one in answer.get("items") or []
                )
                continue
            for one in self._trusted(ItemInstanceManager).list(location_id=place):
                if getattr(one, "owner_person_id", None):
                    continue
                if one.item_id and str(one.item_id) not in names:
                    try:
                        names[str(one.item_id)] = str(self._trusted(ItemManager).get(id=one.item_id).name or "Something")
                    except HTTPException:
                        names[str(one.item_id)] = "Something"
                lying.append((str(one.id), one.item_id, names.get(str(one.item_id), "Something"), int(getattr(one, "quantity", None) or 1), place))
        if not lying:
            return []
        spots = {str(row.item_instance_id): (float(row.x or 0), float(row.y or 0)) for row in self._trusted(SceneItemSpotManager).list(scene_id=scene.id)}
        if not area_piles and self._is_area_map(scene):
            lying = [one for one in lying if one[0] in spots]
            if not lying:
                return []
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        used = set(taken)
        drawn: list[ViewItem] = []
        # A place's things with no spot of their own lie together on one square, kept clear of the
        # people (2026-12-02: twenty diamonds strewn between the cast at The Leaning Lantern), and the
        # map draws them as one pile.
        piles: dict[str, tuple[float, float]] = {}
        used |= {_cell(*spots[one[0]], grid) for one in lying if one[0] in spots}
        from zephyrex.extensions.rpg_scene.Stamps import item_stamp, set_out, tableware

        # Tableware with no spot of its own is set out on the scene's tables and counters as stamps
        # (the operator, 2026-12-03: "Items should be rendered on tables as stamps where sensible"),
        # a table that's overturned or gone no longer holding anything.
        surfaces = [
            (one.x, one.y, one.width, one.height) for one in (tiles or []) if one.surface and not one.state and not one.is_hidden
        ]
        laid = [one for one in sorted(lying) if one[0] not in spots and tableware(one[2])] if surfaces else []
        on_tables = dict(zip((one[0] for one in laid), set_out(surfaces, [one[3] for one in laid])))
        for instance_id, item_id, name, quantity, place in sorted(lying):
            spot = spots.get(instance_id)
            if on_tables.get(instance_id):
                shown = on_tables[instance_id]
                x, y = shown[0]
                drawn.append(
                    ViewItem(
                        id=instance_id, item_id=str(item_id) if item_id else None, name=name or "Something", quantity=quantity,
                        x=x, y=y, location_id=place, stamp_url=item_stamp(name), places=[[px, py] for px, py in shown],
                    )
                )
                continue
            if spot is not None:
                column, row = _cell(spot[0], spot[1], grid)
                x, y = column * grid, row * grid
            else:
                if place not in piles:
                    piles[place] = self._free_cell(scene, places[place], used, gap=2)
                x, y = piles[place]
            used.add(_cell(x, y, grid))
            drawn.append(
                ViewItem(
                    id=instance_id, item_id=str(item_id) if item_id else None, name=name or "Something",
                    quantity=quantity, x=x, y=y, location_id=place, stamp_url=item_stamp(name),
                )
            )
        return drawn

    def _is_area_map(self, scene: Any) -> bool:
        """A map of an area (a district, a town and up), not of a building, a room or a battlemap."""
        place = self._get(LocationManager, scene.location_id) if getattr(scene, "location_id", None) else None
        return str(getattr(place, "kind", None) or "") in AREA_KINDS

    def items_here_for(self, scene_id: str) -> dict[str, Any]:
        """What lies on a scene (items_here): each item the map draws, where it's drawn, for the
        campaign's GM or a member of it; anyone else the same 404 as a missing scene."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or (str(self.requester.id) not in _campaign_gms(campaign) and (campaign is None or not self._is_member(campaign))):
            raise _not_found("SceneModel")
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        tokens = {_cell(one.x, one.y, grid) for one in self._trusted(SceneTokenManager).list(scene_id=scene.id)}
        return {
            "scene_id": scene.id,
            "items": [
                {"item_instance_id": one.id, "item_id": one.item_id, "name": one.name, "quantity": one.quantity, "x": one.x, "y": one.y, "location_id": one.location_id}
                for one in self._items_on(scene, tokens, self._tiles_of(scene, True))
            ],
        }

    def _empty_view(self, scene: Any) -> dict[str, Any]:
        """A scene's map with nothing on it: for a player of the campaign with no token there."""
        return {
            "scene_id": scene.id,
            "name": scene.name,
            "width": scene.width,
            "height": scene.height,
            "grid_size": float(scene.grid_size or DEFAULT_GRID_SIZE),
            "grid_distance": float(scene.grid_distance or DEFAULT_GRID_DISTANCE),
            "grid_units": scene.grid_units or "ft",
            "background_color": scene.background_color,
            "gm": False,
            "viewer": None,
            "lit": False,
            "tokens": [],
            "walls": [],
            "background_url": self._drawn_background(scene),
            "tiles": self._tiles_of(scene, False),
        }

    def _gms_of(self, campaign: Any) -> set[str]:
        """Who is a campaign's GM: its owner, or its creator for a campaign made without one."""
        return _campaign_gms(campaign)

    def activate_scene_for(self, scene_id: str) -> SceneSummary:
        """Make a scene its campaign's current scene, and no other: the campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        scenes = self._trusted(SceneManager)
        for other in scenes.list(campaign_id=scene.campaign_id):
            if other.id != scene.id and other.is_active:
                # is_active is server-written (activate only): out of the client's Update schema.
                scenes.update_trusted(id=other.id, is_active=False)
        return self._summarize(scenes.update_trusted(id=scene.id, is_active=True))

    def _is_member(self, campaign: Any) -> bool:
        """The campaign's GM, or a player with a character in it."""
        requester = str(self.requester.id)
        if requester in self._gms_of(campaign):
            return True
        return any(
            requester in _controllers(self.model_registry, person)
            for person in self._trusted(PersonManager).list(campaign_id=campaign.id)
        )

    def current_scene_for(self, campaign_id: str) -> Optional[SceneSummary]:
        """A campaign's current scene, for its GM and its players (scenes are the GM's rows, so a
        player's own read would miss them: membership is checked here and the scene read as the
        system). With none active, its first scene becomes current; with no scene at all, a default
        one is made where the party is (default_scene_for), so the map is never empty."""
        campaign = self._get(CampaignManager, campaign_id)
        if campaign is None or not self._is_member(campaign):
            return None
        scenes = sorted(
            self._trusted(SceneManager).list(campaign_id=campaign.id),
            key=lambda one: one.created_at.timestamp() if one.created_at else 0,
        )
        for scene in scenes:
            if scene.is_active:
                return self._summarize(scene)
        if scenes:
            # None active: where the party is, else the first.
            first = self._party_scene(campaign.id, scenes) or scenes[0]
            return self._summarize(self._trusted(SceneManager).update_trusted(id=first.id, is_active=True))
        made = self.default_scene_for(campaign)
        return None if made is None else self._summarize(made)

    def _world(self, campaign: Any, gm: bool) -> tuple[dict[str, ScopedPlace], list[ScopedPerson]]:
        """The campaign's places (its setting's canon too: a scenario's house can sit in a canon
        town) and its people, through the wiki's world_entities. Read as the campaign's GM: the
        caller is a member (checked), and a player can't read the GM's campaign row the wiki checks
        first; a GM-only record is then left out for anyone but the GM."""
        campaign_id = campaign.id
        reader = str(self.requester.id) if gm else str(campaign.user_id or campaign.created_by_user_id)
        world_entities = loaded_ability(self.model_registry, "rpg_core", "world_entities")
        if world_entities is None:
            raise HTTPException(status_code=503, detail={"message": "The wiki's world_entities isn't loaded"})
        found: list[dict[str, Any]] = []
        # Places with the setting's canon, people the campaign's own (canon people are never drawn):
        # each a separate read, at the wiki's largest page, since every page of a setting's canon
        # costs a full era check (2026-12-02: an older campaign's Area sat loading for 40 s).
        for kinds, setting in ((["location"], True), (["person"], False)):
            after: Optional[str] = None
            while True:
                page = world_entities(
                    self.model_registry, reader, campaign_id, kinds=kinds, after=after, limit=WORLD_PAGE, include_setting=setting
                )
                found.extend(page.get("world_entities") or [])
                after = page.get("next")
                if not after:
                    break
        shown = [one for one in found if not one.get("deleted") and (gm or not one.get("gm_only"))]
        kinds = {person.id: getattr(person, "kind", None) for person in self._trusted(PersonManager).list(campaign_id=campaign_id)}
        place_ids = sorted({one["id"] for one in shown if one.get("kind") == "location"})
        locations = self._trusted(LocationManager)
        # A place's kind (city, building, room) isn't in world_entities: one read for them all.
        place_kinds = (
            {str(row.id): getattr(row, "kind", None) for row in locations.list(filters=[FieldComparison(locations.Model, "id", "in", place_ids)]) or []}
            if place_ids
            else {}
        )
        places = {
            one["id"]: ScopedPlace(one["id"], one.get("name") or "", place_kinds.get(one["id"]), one.get("parent_id"), one.get("picture"))
            for one in shown
            if one.get("kind") == "location"
        }
        people = [
            ScopedPerson(
                one["id"], one.get("name") or "", one.get("location_id"), kinds.get(one["id"]) == "pc", one.get("picture"),
                unnamed_as=one.get("unnamed_as"),
            )
            for one in shown
            if one.get("kind") == "person" and not one.get("canon")
        ]
        return places, people

    def _as_the_party_knows(self, campaign: Any, people: list[ScopedPerson], scenes: list[Any]) -> list[ScopedPerson]:
        """The people as the party knows them (operator, 2026-12-04: "True locations of npcs should
        never be shown on the area maps etc unless they are known. Last known location only
        (indicated with a different cloudy token border), and people never seen shouldn't be shown at
        all"): an NPC with a token the party can see on its current scene is where they are; one the
        party has seen before is where they last saw them (the wiki's party_sightings), last_known;
        anyone else is left out. A name the party doesn't know (the wiki's known_names) reads as the
        person's unnamed_as. The PCs are as they are. For anyone but the campaign's GM."""
        import dataclasses

        def ask(ability: str) -> dict[str, Any]:
            found = loaded_ability(self.model_registry, "rpg_core", ability)
            if found is None:
                return {}
            answer = found(self.model_registry, str(env("SYSTEM_ID")), str(campaign.id))
            if hasattr(answer, "__await__"):
                # A coroutine can't be run here; the scope reads as if the wiki had no answer.
                answer.close()
                return {}
            return dict(answer or {})

        active = next((one for one in scenes if one.is_active), None)
        present = (
            {str(row.person_id) for row in self._trusted(SceneTokenManager).list(scene_id=active.id) if row.person_id and not row.is_hidden}
            if active is not None
            else set()
        )
        seen = {
            str(one["person_id"]): str(one["location_id"])
            for one in ask("party_sightings").get("sightings") or []
            if one.get("person_id") and one.get("location_id")
        }
        known = {str(one) for one in ask("known_names").get("party") or []}
        shown: list[ScopedPerson] = []
        for one in people:
            name = one.name if one.is_pc or one.id in known else (one.unnamed_as or "Someone")
            if one.is_pc or one.id in present:
                shown.append(dataclasses.replace(one, name=name))
            elif one.id in seen:
                shown.append(dataclasses.replace(one, name=name, location_id=seen[one.id], last_known=True))
        return shown

    def scope_for(self, body: ScopeRequest) -> ScopeOut:
        """A place at its scope, for the campaign's GM and players (operator, 2026-11-24: a
        scope-out mode, "the town instead of the house, with a group token for each group of notable
        NPCs if multiple occupy the same building"). Its markers are the places directly inside it
        that NPCs are in, however deep, each a group; the party is its own group where it is. With no
        place named: the current scene's, else the party's. See rpg_scene.Scopes."""
        campaign = self._get(CampaignManager, body.campaign_id)
        if campaign is None or not self._is_member(campaign):
            raise _not_found("CampaignModel")
        gm = str(self.requester.id) in self._gms_of(campaign) and not body.as_player
        places, people = self._world(campaign, gm)
        scenes = sorted(
            self._trusted(SceneManager).list(campaign_id=campaign.id),
            key=lambda one: (not one.is_active, one.created_at.timestamp() if one.created_at else 0),
        )
        if not gm:
            people = self._as_the_party_knows(campaign, people, scenes)
        location_id = body.location_id
        if location_id is None:
            location_id = next((one.location_id for one in scenes if one.is_active and getattr(one, "location_id", None)), None)
        if location_id is None:
            location_id = next((one.location_id for one in people if one.is_pc and one.location_id), None)
        if location_id is None or location_id not in places:
            raise HTTPException(status_code=422, detail={"message": "No place to show: name one of the campaign's places"})
        scene = next((one for one in scenes if getattr(one, "location_id", None) == location_id), None)
        positions: dict[str, tuple[float, float]] = {}
        if scene is not None and scene.width and scene.height:
            for region in self._trusted(SceneRegionManager).list(scene_id=scene.id):
                boxes = [box for box in (shape_box(shape) for shape in region.shapes or []) if box]
                if getattr(region, "location_id", None) and boxes:
                    left, top, right, bottom = boxes[0]
                    positions[region.location_id] = ((left + right) / 2 / float(scene.width), (top + bottom) / 2 / float(scene.height))
        gms = self._gms_of(campaign)
        for pinned in self._trusted(ScopePlaceManager).list(campaign_id=campaign.id):
            # Only the GM's pins count: the table is open to REST like the rest, but the map is theirs.
            if str(getattr(pinned, "created_by_user_id", "")) in gms and pinned.x is not None and pinned.y is not None:
                positions[pinned.location_id] = (float(pinned.x), float(pinned.y))
        scoped = scope_of(places, people, location_id, positions)

        def person(one: ScopedPerson) -> ScopePerson:
            return ScopePerson(person_id=one.id, name=one.name, picture=self._drawn_portrait(one.id, one.picture), last_known=one.last_known)

        def place(one: ScopedPlace) -> ScopePlace:
            return ScopePlace(id=one.id, name=one.name, kind=one.kind, picture=one.picture)

        markers = [
            ScopeMarker(
                location_id=group.place.id,
                name=group.place.name,
                kind=group.place.kind,
                picture=group.place.picture,
                x=group.x,
                y=group.y,
                placed=group.placed,
                people=[person(one) for one in group.npcs],
                count=len(group.npcs),
                last_known=all(one.last_known for one in group.npcs),
            )
            for group in scoped.groups
            if group.npcs
        ]
        parties = [
            ScopeParty(location_id=group.place.id, x=party_spot(group)[0], y=party_spot(group)[1], people=[person(one) for one in group.party])
            for group in scoped.groups
            if group.party
        ]
        if scoped.here_party:
            parties.append(ScopeParty(location_id=location_id, x=0.5, y=0.5, people=[person(one) for one in scoped.here_party]))
        return ScopeOut(
            campaign_id=campaign.id,
            location=place(scoped.place),
            scope=scoped.place.kind,
            parent=None if scoped.parent is None else place(scoped.parent),
            path=[place(one) for one in scoped.path],
            background=ScopeBackground(
                url=None if scene is None else self._drawn_background(scene),
                scene_id=None if scene is None else scene.id,
                label=scoped.place.name,
            ),
            markers=markers,
            parties=parties,
            here=[person(one) for one in scoped.here_npcs],
        )

    def place_on_scope_for(self, body: PlaceOnScopeRequest) -> ScopeOut:
        """Pin a place's marker on its parent's map (the GM drags the Halloway house to where it
        stands on the town map); returns the parent's scope. The campaign's GM only."""
        campaign = self._get(CampaignManager, body.campaign_id)
        if campaign is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("CampaignModel")
        places, _ = self._world(campaign, True)
        place = places.get(body.location_id)
        if place is None or not place.parent_id or place.parent_id not in places:
            raise HTTPException(status_code=422, detail={"message": "That place has no parent map to sit on"})
        mine = ScopePlaceManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
        held = [one for one in mine.list(campaign_id=campaign.id, location_id=place.id)]
        if held:
            mine.update(id=held[0].id, x=body.x, y=body.y)
            for extra in held[1:]:
                mine.delete(id=extra.id)
        else:
            mine.create(campaign_id=campaign.id, location_id=place.id, x=body.x, y=body.y)
        return self.scope_for(ScopeRequest(campaign_id=campaign.id, location_id=place.parent_id))

    def default_scene_for(self, campaign: Any) -> Any | None:
        """A plain grid scene for a campaign with none, made as its GM and made current: at the
        players' characters' wiki location (named after it, as its map), with a token for each
        character there, placed from the centre outward; with no location, the players' characters.
        None for a campaign without a GM."""
        gm = next(iter(sorted(self._gms_of(campaign))), None)
        if gm is None:
            return None
        # In a fixed order (by name, then id), so the same campaign always gets the same scene
        # (Zephyrex RPG's find on dev: two starts of one scenario opened in two places).
        persons = sorted(self._trusted(PersonManager).list(campaign_id=campaign.id), key=lambda one: (str(one.name or ""), str(one.id)))
        players = [one for one in persons if _controllers(self.model_registry, one) or getattr(one, "kind", None) == "pc"]
        # Where the party is: the place most of the player characters stand in (the opening
        # place), a tie going to the first by name; else where most of anyone stands.
        place = _most_common([one.location_id for one in players if getattr(one, "location_id", None)])
        if place is None:
            place = _most_common([one.location_id for one in persons if getattr(one, "location_id", None)])
        present = [one for one in persons if place is not None and getattr(one, "location_id", None) == place] or players
        location = None if place is None else self._get(LocationManager, place)
        as_gm = lambda manager: manager(requester_id=gm, model_registry=self.model_registry)  # noqa: E731
        grid = DEFAULT_GRID_SIZE
        scene = as_gm(SceneManager).create(
            name=(getattr(location, "name", None) or getattr(campaign, "name", None) or "The table"),
            campaign_id=campaign.id,
            location_id=place,
            width=int(20 * grid),
            height=int(15 * grid),
        )
        taken: set[tuple[int, int]] = set()
        tokens = as_gm(SceneTokenManager)
        for person in present:
            x, y = self._free_cell(scene, self._arrival_point(scene), taken, gap=self._arrival_gap(scene))
            taken.add(_cell(x, y, grid))
            tokens.create(
                name=person.name or "Character",
                scene_id=scene.id,
                person_id=person.id,
                x=x,
                y=y,
                disposition="friendly" if person in players else "neutral",
            )
        return self._trusted(SceneManager).update_trusted(id=scene.id, is_active=True)

    def copy_scenes_for(self, from_campaign_id: str, to_campaign_id: str, id_map: dict[str, str]) -> list[SceneSummary]:
        """Copy a campaign's scenes, with everything on them (art link, walls and doors, lights,
        regions, tokens), and its GM's marker pins into another campaign: a scenario's maps into a
        playthrough started from it. ``id_map`` maps the source's wiki ids (persons, locations)
        to the copies' (the wiki's instantiate); ids not in it are kept. The source scene that was
        current is current in the copy (else the first). For the target campaign's GM, who can read
        the source campaign."""
        target = self._get(CampaignManager, to_campaign_id)
        if target is None or str(self.requester.id) not in self._gms_of(target):
            raise _not_found("CampaignModel")
        try:
            CampaignManager(requester_id=str(self.requester.id), model_registry=self.model_registry).get(id=from_campaign_id)
        except HTTPException:
            raise _not_found("CampaignModel") from None
        gm = str(self.requester.id)
        mapped = dict(id_map)
        skip = {"id", "created_at", "updated_at", "created_by_user_id", "updated_by_user_id", "deleted_at", "deleted_by_user_id"}

        def copy(manager: type[Any], row: Any, **overrides: Any) -> Any:
            creatable = set(manager._model.Create.model_fields)
            # A column left null is the Create's default, not a null it may refuse (a region's
            # behaviours stored as null failed the whole copy).
            fields = {key: value for key, value in row.model_dump().items() if key in creatable and key not in skip and value is not None}
            # A note's entity too: a pin's place or person is the playthrough's copy.
            for key in ("person_id", "location_id", "scene_level_id", "scene_feature_id", "entity_id"):
                if fields.get(key) is not None:
                    fields[key] = mapped.get(fields[key], fields[key])
            fields.update(overrides)
            made = manager(requester_id=gm, model_registry=self.model_registry).create(**fields)
            mapped[row.id] = made.id
            return made

        copied: list[tuple[Any, Any]] = []
        sources = sorted(
            self._trusted(SceneManager).list(campaign_id=from_campaign_id),
            key=lambda one: one.created_at.timestamp() if one.created_at else 0,
        )
        from zephyrex.lib.Logging import logger

        parts = (SceneLevelManager, SceneFeatureManager, SceneWallManager, SceneLightManager,
                 SceneTileManager, SceneNoteManager, SceneRegionManager, SceneTokenManager)
        for source in sources:
            try:
                scene = copy(SceneManager, source, campaign_id=to_campaign_id)
            except Exception as error:  # noqa: BLE001 - a scene that can't be copied is reported, the rest go on
                logger.warning(f"rpg_scene: scene {source.id} ({source.name}) not copied to {to_campaign_id}: {error}")
                continue
            copied.append((source, scene))
        # What is on the scenes, one insert per table (Zephyrex RPG, 2026-12-08: copied row by row
        # through each manager's create, the scenes of a start took 1 to 7.5 minutes as starts ran
        # together). Should that fail, row by row: one row the copy can't make is logged and left
        # out, never the whole map lost.
        if copied and not self._bulk_copy_parts(parts, {source.id: scene.id for source, scene in copied}, gm, mapped):
            for source, scene in copied:
                for part in parts:
                    for row in self._trusted(part).list(scene_id=source.id):
                        if row.id in mapped:
                            continue
                        try:
                            copy(part, row, scene_id=scene.id)
                        except Exception as error:  # noqa: BLE001
                            logger.warning(f"rpg_scene: {part.__name__} row {row.id} of scene {source.id} not copied: {error}")
        # The GM's marker pins on the scope maps (scope_places), onto the copied places. Only the
        # source GM's count there (scope_for), so only theirs come across.
        source_gms = self._gms_of(self._get(CampaignManager, from_campaign_id))
        for pin in self._trusted(ScopePlaceManager).list(campaign_id=from_campaign_id):
            if str(getattr(pin, "created_by_user_id", "")) in source_gms and pin.x is not None and pin.y is not None:
                try:
                    copy(ScopePlaceManager, pin, campaign_id=to_campaign_id)
                except Exception as error:  # noqa: BLE001
                    logger.warning(f"rpg_scene: scope pin {pin.id} not copied: {error}")
        if not copied:
            return []
        # The play opens where the story does: the scene of the party's starting place, else the
        # scenario's current one (the operator: The Missing Merchant opens in the Halloway parlour, so
        # its house map, not the town).
        current = self._party_scene(to_campaign_id, [scene for _, scene in copied]) or next(
            (scene for source, scene in copied if source.is_active), copied[0][1]
        )
        scenes = self._trusted(SceneManager)
        for other in scenes.list(campaign_id=to_campaign_id):
            if other.is_active and other.id != current.id:
                scenes.update_trusted(id=other.id, is_active=False)
        scenes.update_trusted(id=current.id, is_active=True)
        self._place_who_is_present(to_campaign_id, gm)
        return [self._summarize(self._get(SceneManager, scene.id) or scene) for _, scene in copied]

    def _bulk_copy_parts(self, parts: tuple[type[Any], ...], scene_ids: dict[str, str], gm: str, mapped: dict[str, str]) -> bool:
        """The live rows on the source scenes copied onto their copies as the GM's, one insert per
        table in ``parts`` order (a level or feature before the walls and lights it made), the
        stored values as they are, its references remapped through ``mapped`` (which takes each new
        id). All or nothing: False, nothing written and ``mapped`` as it was, when an insert fails."""
        import uuid
        from datetime import datetime, timezone

        from sqlalchemy import insert, select, true

        from zephyrex.lib.Logging import logger

        remap = ("scene_id", "person_id", "location_id", "scene_level_id", "scene_feature_id", "entity_id")
        fresh = {"id", "created_at", "created_by_user_id", "updated_at", "updated_by_user_id", "deleted_at", "deleted_by_user_id"}
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        made: dict[str, str] = {}
        touched: list[str] = []
        session = self.model_registry.DB.session()
        try:
            for manager in parts:
                table = manager(requester_id=env("ROOT_ID"), model_registry=self.model_registry).DB.__table__
                live = table.c.deleted_at.is_(None) if "deleted_at" in table.c else true()
                rows = session.execute(select(table).where(table.c.scene_id.in_(list(scene_ids)), live)).mappings().all()
                if not rows:
                    continue
                values = []
                for row in sorted(rows, key=lambda one: (one["created_at"] or now, str(one["id"]))):
                    one = {key: value for key, value in row.items() if key not in fresh}
                    one["scene_id"] = scene_ids[row["scene_id"]]
                    for key in remap[1:]:
                        if one.get(key) is not None:
                            one[key] = made.get(one[key]) or mapped.get(one[key], one[key])
                    new_id = str(uuid.uuid4())
                    made[str(row["id"])] = new_id
                    one.update(id=new_id, created_at=now, created_by_user_id=gm)
                    if "updated_at" in table.c:
                        one.update(updated_at=now, updated_by_user_id=gm)
                    values.append(one)
                session.execute(insert(table), values)
                touched.append(table.name)
            session.commit()
        except Exception as error:  # noqa: BLE001 - the caller copies row by row instead
            session.rollback()
            logger.warning(f"rpg_scene: a bulk copy of {len(scene_ids)} scenes' parts failed, copying row by row: {error}")
            return False
        finally:
            session.close()
        mapped.update(made)
        try:
            from zephyrex.logic.AbstractLogicManager.manager import _cache_sync_run, get_entity_cache

            cache = get_entity_cache()
            for name in touched if cache is not None else []:
                _cache_sync_run(cache.invalidate_table(name))
        except Exception:  # noqa: BLE001 - a stale cache entry expires; the rows are right
            pass
        return True

    def _place_who_is_present(self, campaign_id: str, gm: str) -> int:
        """Everyone of the campaign standing somewhere a map shows (the operator, 2026-11-25: "tokens
        placed for who's present") gets a token there when they have none on any of its maps: the
        picked pregens (a scenario has no tokens for its party), and anyone else the scenario left
        off. At their place's region centre or the scene's entry, spread a cell apart; made as the
        GM, as pilot_token makes them. How many were placed."""
        scenes = self._trusted(SceneManager).list(campaign_id=campaign_id)
        tokens = self._trusted(SceneTokenManager)
        held = {token.person_id for scene in scenes for token in tokens.list(scene_id=scene.id) if token.person_id}
        mine = SceneTokenManager(requester_id=gm, model_registry=self.model_registry)
        taken: dict[str, set[tuple[int, int]]] = {}
        placed = 0
        people = sorted(
            (one for one in self._trusted(PersonManager).list(campaign_id=campaign_id) if getattr(one, "location_id", None) and one.id not in held),
            key=lambda one: (getattr(one, "kind", None) != "pc", str(one.name or ""), str(one.id)),
        )
        for person in people:
            # The party stands on the nearest map that shows their place. Anyone else only on a map
            # of their own place, or its region on one (Zephyrex RPG, 2026-12-08: The Missing
            # Merchant's townsfolk, in houses with no map, crowded round the town map's entry).
            found = self._place_of(campaign_id, person.location_id, exact=getattr(person, "kind", None) != "pc")
            if found is None:
                continue
            scene, point = found
            grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
            if scene.id not in taken:
                taken[scene.id] = {
                    _cell(token.x, token.y, grid) for token in tokens.list(scene_id=scene.id)
                }
            x, y = self._free_cell(scene, point, taken[scene.id], gap=self._arrival_gap(scene))
            taken[scene.id].add(_cell(x, y, grid))
            mine.create(
                name=getattr(person, "name", None) or "Token", scene_id=scene.id, person_id=person.id, x=x, y=y,
                disposition="friendly" if getattr(person, "kind", None) == "pc" else "neutral",
            )
            placed += 1
        return placed

    def _party_scene(self, campaign_id: str, scenes: list[Any]) -> Any | None:
        """Of ``scenes``, the one where the campaign's party starts: bound to the place its player
        characters are in, else the nearest place above it (a room's house, a house's town); a
        scene bound to the place itself before any other. The first player character by name
        decides; None when no player character is anywhere a scene shows."""
        bound: dict[str, list[Any]] = {}
        # A place opens on its floor 0 (its ground floor), whatever order its floors were made in.
        for scene in sorted(scenes, key=lambda one: int(getattr(one, "floor", None) or 0)):
            if getattr(scene, "location_id", None):
                bound.setdefault(scene.location_id, []).append(scene)
        if not bound:
            return None
        party = sorted(
            (one for one in self._trusted(PersonManager).list(campaign_id=campaign_id) if getattr(one, "kind", None) == "pc" and getattr(one, "location_id", None)),
            key=lambda one: (str(one.name or ""), str(one.id)),
        )
        locations = self._trusted(LocationManager)
        for person in party:
            seen: set[str] = set()
            current: Optional[str] = person.location_id
            while current and current not in seen:
                seen.add(current)
                if current in bound:
                    return bound[current][0]
                try:
                    current = getattr(locations.get(id=current), "parent_id", None)
                except HTTPException:
                    current = None
        return None

    def _arrival_gap(self, scene: Any) -> int:
        """Empty squares kept between arrivals: two on a map with no art, where nothing else says
        where anyone stands and each name needs room (2026-12-02: the cast packed into a block), else
        one."""
        return 1 if self._drawn_background(scene) else 2

    def _arrival_point(self, scene: Any) -> tuple[float, float]:
        """Where arrivals appear: the scene's entry point, else its centre."""
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        width = float(scene.width or 40 * grid)
        height = float(scene.height or 30 * grid)
        x = scene.entry_x if getattr(scene, "entry_x", None) is not None else width / 2
        y = scene.entry_y if getattr(scene, "entry_y", None) is not None else height / 2
        return (float(x), float(y))

    def _place_of(self, campaign_id: str, location_id: str, exact: bool = False) -> tuple[Any, tuple[float, float]] | None:
        """The scene and point a wiki location is on: a region of a campaign scene whose location it
        is (its centre), else a campaign scene whose location it is (its entry), else (unless
        ``exact``) the same for the location's parents, nearest first. None when no map shows it."""
        # A place's floor 0 first: an arrival at a place stands on the floor it opens on.
        scenes = sorted(self._trusted(SceneManager).list(campaign_id=campaign_id), key=lambda one: int(getattr(one, "floor", None) or 0))
        by_id = {scene.id: scene for scene in scenes}
        regions = self._trusted(SceneRegionManager)
        locations = self._trusted(LocationManager)
        seen: set[str] = set()
        current: Optional[str] = location_id
        while current and current not in seen:
            seen.add(current)
            for region in regions.list(location_id=current):
                scene = by_id.get(region.scene_id)
                boxes = [box for box in (shape_box(shape) for shape in region.shapes or []) if box]
                if scene is not None and boxes:
                    left, top, right, bottom = boxes[0]
                    return scene, ((left + right) / 2, (top + bottom) / 2)
            for scene in scenes:
                if getattr(scene, "location_id", None) == current:
                    return scene, self._arrival_point(scene)
            if exact:
                return None
            try:
                current = getattr(locations.get(id=current), "parent_id", None)
            except HTTPException:
                current = None
        return None

    def location_at(self, scene: Any, x: float, y: float) -> Optional[str]:
        """The wiki location a point on a scene stands in: the smallest region with a location that
        holds it, else the scene's own location."""
        best: tuple[float, str] | None = None
        for region in self._trusted(SceneRegionManager).list(scene_id=scene.id):
            if not getattr(region, "location_id", None):
                continue
            for shape in region.shapes or []:
                box = shape_box(shape)
                if box and in_shape((x, y), shape):
                    area = (box[2] - box[0]) * (box[3] - box[1])
                    if best is None or area < best[0]:
                        best = (area, region.location_id)
        return best[1] if best else getattr(scene, "location_id", None)

    def sync_location(self, token: Any, scene: Any) -> Optional[str]:
        """The person's wiki location follows their token: the location under its centre. Written as
        the system once the move itself was allowed (a player may move their token without being
        allowed to edit their person record)."""
        if token.person_id is None:
            return None
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        centre_x = float(token.x or 0) + float(token.width or 1) * grid / 2
        centre_y = float(token.y or 0) + float(token.height or 1) * grid / 2
        location = self.location_at(scene, centre_x, centre_y)
        if location:
            person = self._get(PersonManager, token.person_id)
            if person is not None and getattr(person, "location_id", None) != location:
                self._trusted(PersonManager).update(
                    id=token.person_id, location_id=location
                )
        return location

    def _free_cell(
        self, scene: Any, point: tuple[float, float], taken: set[tuple[int, int]], gap: int = 0,
        blocked: Optional[set[tuple[int, int]]] = None, walk: bool = True,
    ) -> tuple[float, float]:
        """The top-left of the free cell nearest a point, inside the scene, never on a square a wall or
        door crosses (an imported map's). With ``gap``, a cell is free only with that many empty cells
        between it and anyone else, so a crowd arriving together spreads out rather than packing into a
        block (operator, 2026-11-24). Only squares that can be walked to from the point (Vision.walk_layers:
        no wall or closed door between) are offered, nearest by steps, so a crowded room no longer spills
        into a shut room next door (Zephyrex RPG's scen316, 2026-12-20); the straight spiral outward only
        when no square that can be walked to is free."""
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        columns = max(1, int(float(scene.width or 40 * grid) // grid))
        rows = max(1, int(float(scene.height or 30 * grid) // grid))
        if blocked is None:
            blocked = wall_cells((row.points or [] for row in self._trusted(SceneWallManager).list(scene_id=scene.id)), grid, columns, rows)

        def free(at: tuple[int, int]) -> bool:
            if at in blocked:
                return False
            if gap <= 0:
                return at not in taken
            return not any(max(abs(at[0] - one[0]), abs(at[1] - one[1])) <= gap for one in taken)

        cx = min(columns - 1, max(0, int(point[0] // grid)))
        cy = min(rows - 1, max(0, int(point[1] // grid)))
        if walk:
            walls = [_wall(row) for row in self._trusted(SceneWallManager).list(scene_id=scene.id)]
            for spaced in ((True, False) if gap > 0 else (False,)):
                for layer in walk_layers((cx, cy), grid, columns, rows, walls):
                    # Within a step, the spiral's own order: by column, then row.
                    for at in sorted(layer, key=lambda one: (one[0] - cx, one[1] - cy)):
                        if at in blocked:
                            continue
                        if spaced and any(max(abs(at[0] - one[0]), abs(at[1] - one[1])) <= gap for one in taken):
                            continue
                        if not spaced and at in taken:
                            continue
                        return (at[0] * grid, at[1] * grid)
        for ring in range(max(columns, rows)):
            for dx in range(-ring, ring + 1):
                for dy in range(-ring, ring + 1):
                    if max(abs(dx), abs(dy)) != ring:
                        continue
                    at = (cx + dx, cy + dy)
                    if 0 <= at[0] < columns and 0 <= at[1] < rows and free(at):
                        return (at[0] * grid, at[1] * grid)
        # No spaced cell left: the nearest free one at all.
        return self._free_cell(scene, point, taken, blocked=blocked, walk=False) if gap > 0 else (cx * grid, cy * grid)

    def _follow_party(self, campaign_id: str, scene_id: str) -> bool:
        """The map follows the party (the operator, 2026-11-25: Halloway House showed the whole town;
        "random location banners" were the current scene flipping): once every player character on
        any of the campaign's maps stands on ``scene_id``, it becomes the current scene. One of two
        walking off leaves the map with the rest; nothing changes on a turn no one moved. True when
        it switched."""
        scenes = {scene.id: scene for scene in self._trusted(SceneManager).list(campaign_id=campaign_id)}
        target = scenes.get(scene_id)
        if target is None or target.is_active:
            return False
        party = {one.id for one in self._trusted(PersonManager).list(campaign_id=campaign_id) if getattr(one, "kind", None) == "pc"}
        if not party:
            return False
        tokens = self._trusted(SceneTokenManager)
        on_maps = {
            token.person_id: token.scene_id
            for one in scenes
            for token in tokens.list(scene_id=one)
            if token.person_id in party
        }
        if not on_maps or any(where != scene_id for where in on_maps.values()):
            return False
        for other in scenes.values():
            if other.is_active and other.id != scene_id:
                self._trusted(SceneManager).update_trusted(id=other.id, is_active=False)
        self._trusted(SceneManager).update_trusted(id=scene_id, is_active=True)
        return True

    def pilot_for(
        self,
        person_id: str,
        location_id: Optional[str] = None,
        scene_id: Optional[str] = None,
        x: Optional[float] = None,
        y: Optional[float] = None,
        max_distance: Optional[float] = None,
    ) -> PilotOut:
        """The GM (agent) moves a character to a wiki location, or to a point on a scene. On the
        same scene the token walks a path round walls (find_path: the player-move wall rule, within
        the scene), at most ``max_distance`` scene units when given; on another scene it leaves its
        old one and appears at the target's region centre or entry, on the nearest free cell. A place
        on no map takes the character off the maps (their tokens removed). The person's location
        follows. The campaign's GM only."""
        person = self._get(PersonManager, person_id)
        campaign_id = None if person is None else getattr(person, "campaign_id", None)
        campaign = None if campaign_id is None else self._get(CampaignManager, campaign_id)
        if person is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("PersonModel")
        if (location_id is None) == (scene_id is None):
            raise HTTPException(status_code=422, detail={"message": "Give either a location or a scene"})
        tokens = self._trusted(SceneTokenManager)
        scenes = {scene.id: scene for scene in self._trusted(SceneManager).list(campaign_id=campaign_id)}
        held = [token for token in tokens.list(person_id=person_id) if token.scene_id in scenes]
        if scene_id is not None:
            scene = scenes.get(scene_id)
            if scene is None:
                raise _not_found("SceneModel")
            point = (float(x), float(y)) if x is not None and y is not None else self._arrival_point(scene)
        else:
            found = self._place_of(campaign_id, location_id or "")
            if found is None:
                for token in held:
                    tokens.delete(id=token.id)
                if location_id and getattr(person, "location_id", None) != location_id:
                    self._trusted(PersonManager).update(
                        id=person_id, location_id=location_id
                    )
                return PilotOut(person_id=person_id, removed=len(held), location_id=location_id)
            scene, point = found
        grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
        here = next((token for token in held if token.scene_id == scene.id), None)
        removed = 0
        for token in held:
            if token is not here:
                tokens.delete(id=token.id)
                removed += 1
        others = {
            _cell(token.x, token.y, grid)
            for token in tokens.list(scene_id=scene.id)
            if token.person_id != person_id
        }
        if here is None:
            # A point asked for (beside someone, where the GM tapped) is kept close; an arrival at
            # a place or an entry keeps a cell between people, so a crowd spreads out.
            spot = self._free_cell(scene, point, others, gap=0 if x is not None and y is not None else 1)
            # Made as the requester (the campaign's GM, checked above), not the system: a token the
            # system owns is one the GM's own list and edits can't see.
            mine = SceneTokenManager(requester_id=str(self.requester.id), model_registry=self.model_registry)
            token = mine.create(
                name=getattr(person, "name", None) or "Token", scene_id=scene.id, person_id=person_id, x=spot[0], y=spot[1],
                # A player character is the party's (drawn friendly), as the start's placement draws them.
                disposition="friendly" if getattr(person, "kind", None) == "pc" else "neutral",
            )
            # Two calls at once (two server workers) both found no token and both made one (Zephyrex
            # RPG, 2026-12-19: five pairs on one square, 11 to 685 ms apart). Each, after its own is
            # made, keeps the one with the lowest id and removes the rest, so whichever looks last
            # sees both and one token is left, without a lock or a constraint.
            same = sorted((one for one in tokens.list(person_id=person_id) if one.scene_id == scene.id), key=lambda one: str(one.id))
            for extra in same[1:]:
                tokens.delete(id=extra.id)
            if same and same[0].id != token.id:
                token = same[0]
                spot = (float(token.x or 0), float(token.y or 0))
            location = self.sync_location(token, scene)
            self._follow_party(campaign_id, scene.id)
            return PilotOut(person_id=person_id, token_id=token.id, scene_id=scene.id, x=spot[0], y=spot[1], removed=removed, location_id=location)
        start = (float(here.x or 0) + grid / 2, float(here.y or 0) + grid / 2)
        # Walk to a free square: never onto someone (the map review, 2026-11-25: the party and the
        # watch captain stood on one square). A place keeps a square between arrivals; a point asked
        # for takes the nearest free square to it.
        if (int(point[0] // grid), int(point[1] // grid)) != _cell(here.x, here.y, grid):
            free = self._free_cell(scene, point, others, gap=0 if x is not None and y is not None else 1)
            point = (free[0] + grid / 2, free[1] + grid / 2)
        bounds = (float(scene.width or 40 * grid), float(scene.height or 30 * grid))
        walls = [_wall(row) for row in self._trusted(SceneWallManager).list(scene_id=scene.id)]
        path = find_path(start, point, grid, bounds, walls)
        if path is None:
            raise HTTPException(status_code=422, detail={"message": "There's no way through to there"})
        steps = len(path) - 1
        allowed = steps
        if max_distance is not None:
            allowed = min(steps, int(max(0.0, max_distance) // float(scene.grid_distance or DEFAULT_GRID_DISTANCE)))
        stop = path[allowed]
        target = (stop[0] - grid / 2, stop[1] - grid / 2)
        moved = tokens.update(id=here.id, x=target[0], y=target[1])
        location = self.sync_location(moved, scene)
        self._follow_party(campaign_id, scene.id)
        return PilotOut(
            person_id=person_id,
            token_id=here.id,
            scene_id=scene.id,
            x=target[0],
            y=target[1],
            arrived=allowed == steps,
            remaining=(steps - allowed) * float(scene.grid_distance or DEFAULT_GRID_DISTANCE),
            removed=removed,
            location_id=location,
        )

    def move_token_to_scene_for(self, token_id: str, scene_id: str) -> PilotOut:
        """Move a token to another scene of its campaign (someone leaves the docks for the tavern):
        off this scene, onto the target at its entry, on the nearest free cell. A character's token
        goes as pilot_token moves them (one token per person, their wiki location following); a
        token with no character moves as it is. The campaign's GM only."""
        token = self._get(SceneTokenManager, token_id)
        here = None if token is None else self._get(SceneManager, token.scene_id)
        there = self._get(SceneManager, scene_id)
        campaign = None if here is None or here.campaign_id is None else self._get(CampaignManager, here.campaign_id)
        if token is None or here is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneTokenModel")
        if there is None or there.campaign_id != here.campaign_id:
            raise _not_found("SceneModel")
        if token.person_id is not None:
            return self.pilot_for(token.person_id, scene_id=there.id)
        grid = float(there.grid_size or DEFAULT_GRID_SIZE)
        taken = {
            _cell(one.x, one.y, grid)
            for one in self._trusted(SceneTokenManager).list(scene_id=there.id)
        }
        x, y = self._free_cell(there, self._arrival_point(there), taken, gap=self._arrival_gap(there))
        self._trusted(SceneTokenManager).update_trusted(id=token.id, scene_id=there.id, scene_level_id=None, x=x, y=y)
        return PilotOut(person_id="", token_id=token.id, scene_id=there.id, x=x, y=y)

    def remove_person_for(self, scene_id: str, body: RemoveRequest) -> RemoveOut:
        """Take a person's token off a scene (someone leaves, the story not saying where): their wiki
        location is left as it is. False when they had no token there. The campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        campaign = None if scene is None or scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        if scene is None or str(self.requester.id) not in self._gms_of(campaign):
            raise _not_found("SceneModel")
        tokens = self._trusted(SceneTokenManager)
        held = tokens.list(scene_id=scene.id, person_id=body.person_id)
        for token in held:
            tokens.delete(id=token.id)
        return RemoveOut(scene_id=scene.id, person_id=body.person_id, removed=bool(held))

    def place_person_for(self, scene_id: str, body: PlaceRequest) -> PilotOut:
        """Put a person of the campaign on a scene (an NPC the GM just authored): on the nearest free
        cell beside ``near_person_id``'s token there, else at the point given, else at the scene's
        entry. One token per person, as pilot_token keeps it (off any other scene); their wiki
        location follows the scene. The campaign's GM only."""
        scene = self._get(SceneManager, scene_id)
        if scene is None:
            raise _not_found("SceneModel")
        x, y = body.x, body.y
        if body.near_person_id is not None:
            beside = next(iter(self._trusted(SceneTokenManager).list(scene_id=scene.id, person_id=body.near_person_id)), None)
            if beside is not None:
                grid = float(scene.grid_size or DEFAULT_GRID_SIZE)
                x = float(beside.x or 0) + float(beside.width or 1) * grid / 2
                y = float(beside.y or 0) + float(beside.height or 1) * grid / 2
        return self.pilot_for(body.person_id, scene_id=scene.id, x=x, y=y)

    def tokens_for(self, scene_id: str) -> list[SceneTokenOut]:
        """Who is on a scene: each token and the wiki person it stands for. The campaign's GM gets
        every token, hidden ones flagged (a GM-side decision may count them); a member of the
        campaign gets the ones not hidden; anyone else the same 404 as a missing scene."""
        scene = self._get(SceneManager, scene_id)
        if scene is None:
            raise _not_found("SceneModel")
        requester = str(self.requester.id)
        campaign = None if scene.campaign_id is None else self._get(CampaignManager, scene.campaign_id)
        gm = requester in _campaign_gms(campaign)
        rows = list(self._trusted(SceneTokenManager).list(scene_id=scene.id))
        if not gm and (campaign is None or not self._is_member(campaign)):
            raise _not_found("SceneModel")
        return [
            SceneTokenOut(token_id=row.id, name=row.name, entity_id=row.person_id, hidden=bool(row.is_hidden))
            for row in rows
            if gm or not row.is_hidden
        ]

    @custom_route(
        method="POST",
        path="/{scene_id}/activate",
        input_model=ActivateEnvelope,
        output_model=SceneSummary,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Make a scene its campaign's current scene (the campaign's GM)",
    )
    def activate_route(self, scene_id: str, body: ActivateEnvelope) -> SceneSummary:
        return self.activate_scene_for(scene_id)

    @custom_route(
        method="POST",
        path="/{scene_id}/import_uvtt",
        input_model=UvttEnvelope,
        output_model=UvttOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="A Universal VTT map's walls, doors and lights onto a scene, which takes its size and grid (the campaign's GM)",
    )
    def import_uvtt_route(self, scene_id: str, body: UvttEnvelope) -> UvttOut:
        return self.import_uvtt_for(scene_id, body.import_uvtt)

    @custom_route(
        method="POST",
        path="/map_location",
        input_model=LocationMapEnvelope,
        output_model=LocationMapOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="A place's map (a UVTT file, a picture or both) made into its scene (the campaign's GM)",
    )
    async def map_location_route(self, body: LocationMapEnvelope) -> LocationMapOut:
        return await self.map_location_for(body.map_location)

    @custom_route(
        method="GET",
        path="/portrait/{person_id}",
        authentication_type="jwt",
        response_class=Response,
        openapi_tags=("Scenes",),
        summary="A campaign person's uploaded portrait, for the campaign's GM and players",
        expose_in=(ExposeIn.REST,),
    )
    async def portrait_route(self, person_id: str) -> Response:
        return await self.portrait_for(person_id)

    @custom_route(
        method="GET",
        path="/{scene_id}/background",
        authentication_type="jwt",
        response_class=Response,
        openapi_tags=("Scenes",),
        summary="A scene's uploaded map art, for its campaign's GM and players",
        expose_in=(ExposeIn.REST,),
    )
    async def background_route(self, scene_id: str) -> Response:
        return await self.background_for(scene_id)

    @custom_route(
        method="POST",
        path="/scope",
        input_model=ScopeEnvelope,
        output_model=ScopeOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="A place at its scope: the places inside it that people are in, as group markers, and the party",
    )
    def scope_route(self, body: ScopeEnvelope) -> ScopeOut:
        return self.scope_for(body.scope)

    @custom_route(
        method="POST",
        path="/place_on_scope",
        input_model=PlaceOnScopeEnvelope,
        output_model=ScopeOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Pin a place's marker on its parent's map (the campaign's GM); returns the parent's scope",
    )
    def place_on_scope_route(self, body: PlaceOnScopeEnvelope) -> ScopeOut:
        return self.place_on_scope_for(body.place_on_scope)

    @custom_route(
        method="POST",
        path="/current",
        input_model=CurrentEnvelope,
        output_model=CurrentOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="A campaign's current scene, or none",
    )
    def current_route(self, body: CurrentEnvelope) -> CurrentOut:
        return CurrentOut(scene=self.current_scene_for(body.current.campaign_id))

    @custom_route(
        method="POST",
        path="/{scene_id}/place",
        input_model=PlaceEnvelope,
        output_model=PilotOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Put a person on a scene beside another's token, at a point, or at the entry (the campaign's GM)",
    )
    def place_route(self, scene_id: str, body: PlaceEnvelope) -> PilotOut:
        return self.place_person_for(scene_id, body.place)

    @custom_route(
        method="POST",
        path="/{scene_id}/remove",
        input_model=RemoveEnvelope,
        output_model=RemoveOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Take a person's token off a scene, their wiki location left as it is (the campaign's GM)",
    )
    def remove_route(self, scene_id: str, body: RemoveEnvelope) -> RemoveOut:
        return self.remove_person_for(scene_id, body.remove)

    @custom_route(
        method="POST",
        path="/copy",
        input_model=CopyEnvelope,
        output_model=CopiedEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Copy a campaign's scenes into another (a scenario's maps into its playthrough; the target's GM)",
    )
    def copy_route(self, body: CopyEnvelope) -> CopiedEnvelope:
        request = body.copy_scenes
        return CopiedEnvelope(scenes=self.copy_scenes_for(request.from_campaign_id, request.to_campaign_id, request.id_map))

    @custom_route(
        method="GET",
        path="/{scene_id}/tokens",
        output_model=SceneTokensOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Who is on a scene: tokens and the wiki persons they stand for (hidden ones for the GM, flagged)",
    )
    def tokens_route(self, scene_id: str) -> SceneTokensOut:
        return SceneTokensOut(scene_tokens=self.tokens_for(scene_id))

    @custom_route(
        method="POST",
        path="/{scene_id}/view",
        input_model=ViewEnvelope,
        output_model=ViewResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="What to draw of a scene for the requester: the GM's whole view, or a player's token's sight",
    )
    def view_route(self, scene_id: str, body: ViewEnvelope) -> ViewResultEnvelope:
        return ViewResultEnvelope(view=self.view_for(scene_id, body.view))

    @custom_route(
        method="POST",
        path="/{scene_id}/reset_fog",
        input_model=ResetFogEnvelope,
        output_model=ResetFogOut,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Reset fog memory on a scene: one character's, or everyone's (the campaign's GM)",
    )
    def reset_fog_route(self, scene_id: str, body: ResetFogEnvelope) -> ResetFogOut:
        return self.reset_fog_for(scene_id, body.reset_fog)

    @custom_route(
        method="POST",
        path="/{scene_id}/stamps",
        input_model=StampsRequestEnvelope,
        output_model=StampsEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="A scene's stamps with their states, hidden or gone ones too (the campaign's GM)",
    )
    def stamps_route(self, scene_id: str, body: StampsRequestEnvelope) -> StampsEnvelope:
        return StampsEnvelope(stamps=self.stamps_for(scene_id))

    @custom_route(
        method="POST",
        path="/{scene_id}/stamp",
        input_model=StampChangeEnvelope,
        output_model=StampChangedEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="Change one stamp in play: its state, or hidden or shown (the campaign's GM; set_stamp's route)",
    )
    def stamp_route(self, scene_id: str, body: StampChangeEnvelope) -> StampChangedEnvelope:
        changed = self.set_stamp_for(scene_id, body.stamp.stamp, body.stamp.state, body.stamp.is_hidden)
        return StampChangedEnvelope(stamp=next(one for one in self.stamps_for(scene_id) if one.id == changed["id"]))

    @custom_route(
        method="POST",
        path="/{scene_id}/snapshot",
        input_model=SnapshotEnvelope,
        output_model=SnapshotResultEnvelope,
        authentication_type="jwt",
        expose_in=(ExposeIn.REST,),
        openapi_tags=("Scenes",),
        summary="What a token perceives in its scene, decided on the server (A23)",
    )
    def snapshot_route(self, scene_id: str, body: SnapshotEnvelope) -> SnapshotResultEnvelope:
        return SnapshotResultEnvelope(snapshot=self.snapshot_for(scene_id, body.snapshot))


SceneModel.Manager = SceneManager

# Live rooms (server-framework `rooms`; inert when the app doesn't load it): everything on a scene
# changes in that scene's room. Changes carry no record data, so a hidden token's move never leaks;
# viewers refetch through scene_snapshot, the one place sight is decided.
# A scene is also news in its campaign's room (list-level: a scene added, renamed, removed); what's
# on it stays in the scene's own room, so a campaign page doesn't hear every token move.
room_of(
    SceneManager,
    lambda scene: [("scene", scene.id)] + ([("campaign", scene.campaign_id)] if scene.campaign_id else []),
)
for _part in (
    SceneLevelManager,
    SceneFeatureManager,
    SceneTokenManager,
    SceneWallManager,
    SceneLightManager,
    SceneTileManager,
    SceneNoteManager,
    SceneRegionManager,
):
    room_of(_part, lambda record: ("scene", record.scene_id) if record.scene_id else None)


def _campaign_owner(model_registry: Any, scene: Any) -> Optional[str]:
    """Who owns the scene's campaign (its GM), or None for a scene with no campaign."""
    if getattr(scene, "campaign_id", None) is None:
        return None
    try:
        campaign = CampaignManager.trusted(model_registry).get(id=scene.campaign_id)
    except HTTPException:
        return None
    owner = getattr(campaign, "created_by_user_id", None)
    return str(owner) if owner else None


def drop_where_fallen(model_registry: Any, person_id: str, scene_id: str) -> int:
    """A fallen combatant's carried things lie where the body fell (the operator, 2026-11-26: loot
    from the fallen): each thing they carry is dropped at their place (the wiki's drop_item: still
    theirs by right, only no longer carried), and its spot on the scene recorded at their token, so
    the map draws it there and Loot lists it. How many. On a wiki without drop_item, the instances
    they own are unowned and placed there instead."""
    try:
        from zephyrex.extensions.world_inventory.BLL_WorldInventory import ItemInstanceManager  # type: ignore[import-not-found]
    except ImportError:
        return 0
    from zephyrex.extensions.rpg_scene.WikiItems import carried_by, wiki_items

    scene = SceneManager.trusted(model_registry).get(id=scene_id)
    token = next(iter(SceneTokenManager.trusted(model_registry).list(scene_id=scene_id, person_id=person_id)), None)
    person = PersonManager.trusted(model_registry).get(id=person_id)
    place = getattr(person, "location_id", None) or getattr(scene, "location_id", None)
    if place is None:
        return 0
    spots = SceneItemSpotManager.trusted(model_registry)
    held = carried_by(model_registry, env("SYSTEM_ID"), person_id)
    if held is not None:
        dropped = 0
        drawn = {str(one.item_instance_id) for one in spots.list(scene_id=scene_id)}
        # Dropped as the campaign's GM, so a split stack's new rows are the game's, not SYSTEM's (since
        # server-framework 2bbeafdf a SYSTEM row is everyone's only on a catalog; Zephyrex RPG Wiki, 2026-12-08).
        dropper = _campaign_owner(model_registry, scene) or env("SYSTEM_ID")
        for one in held:
            answer = wiki_items(
                model_registry, "drop_item", dropper, person_id=person_id, item_instance_id=str(one["item_instance_id"]), location_id=str(place)
            ) or {}
            lying = str(answer.get("item_instance_id") or one["item_instance_id"])
            dropped += 1
            if token is not None and lying not in drawn:
                spots.create(scene_id=scene_id, item_instance_id=lying, x=float(token.x or 0), y=float(token.y or 0))
                drawn.add(lying)
        return dropped
    instances = ItemInstanceManager.trusted(model_registry)
    carried = [one for one in instances.list(owner_person_id=person_id)]
    if not carried:
        return 0
    session = model_registry.DB.session()
    try:
        table = instances.DB.__table__
        session.execute(
            table.update().where(table.c.id.in_([str(one.id) for one in carried])).values(owner_person_id=None, location_id=str(place))
        )
        session.commit()
    finally:
        session.close()
    if token is not None:
        for one in carried:
            spots.create(scene_id=scene_id, item_instance_id=str(one.id), x=float(token.x or 0), y=float(token.y or 0))
    return len(carried)


def _copy_on_instantiate(model_registry: Any, requester_id: str, source_id: str, made_id: str, id_map: dict[str, str]) -> None:
    """The wiki's instantiate (a playthrough started from a scenario) copies the scenario's scenes,
    tokens remapped to the copied characters, when the wiki offers the AFTER_INSTANTIATE callbacks."""
    SceneManager(requester_id=requester_id, model_registry=model_registry).copy_scenes_for(source_id, made_id, id_map)


def register_copy(model_registry: Any) -> bool:
    """The copy above registered with the wiki through its published ability
    (register_instantiate_hook, wiki b289c56), so any backend offering it serves; an older wiki
    without it still takes the copy on its AFTER_INSTANTIATE list. Registering twice is a no-op.
    False when neither is there."""
    from zephyrex.extensions.AbstractExtensionProvider import loaded_ability
    from zephyrex.lib.Environment import env

    register = loaded_ability(model_registry, "rpg_core", "register_instantiate_hook")
    if register is not None:
        register(model_registry, str(env("ROOT_ID")), _copy_on_instantiate)
        return True
    try:
        from zephyrex.extensions.rpg_core.BLL_RPGCore import AFTER_INSTANTIATE  # type: ignore[import-not-found,attr-defined]
    except ImportError:
        return False
    if _copy_on_instantiate not in AFTER_INSTANTIATE:
        AFTER_INSTANTIATE.append(_copy_on_instantiate)
    return True
