// SPDX-License-Identifier: AGPL-3.0-or-later
/** The scene view route's answer (server/extensions/rpg_scene: ViewOut), parsed at the boundary. */
import { z } from 'zod';

export const viewSchema = z.object({
  view: z.object({
    scene_id: z.string(),
    name: z.string().nullish(),
    width: z.number().nullish(),
    height: z.number().nullish(),
    grid_size: z.number(),
    grid_distance: z.number(),
    grid_units: z.string(),
    background_color: z.string().nullish(),
    gm: z.boolean(),
    viewer: z.string().nullish(),
    lit: z.boolean(),
    // Drawn under the grid: the scene's own battlemap art, or nothing.
    background_url: z.string().nullish(),
    tokens: z.array(
      z.object({
        id: z.string(),
        name: z.string().nullish(),
        person_id: z.string().nullish(),
        disposition: z.string().nullish(),
        x: z.number(),
        y: z.number(),
        width: z.number(),
        height: z.number(),
        rotation: z.number(),
        is_hidden: z.boolean(),
        // The character's wiki picture, drawn in the token's circle.
        picture_url: z.string().nullish(),
        mine: z.boolean(),
      }),
    ),
    walls: z.array(
      z.object({
        id: z.string(),
        points: z.array(z.array(z.number())),
        door_type: z.string().nullish(),
        door_state: z.string().nullish(),
      }),
    ),
    // Things lying here (unowned item instances at a place this scene shows), at their squares.
    items: z
      .array(
        z.object({
          id: z.string(),
          item_id: z.string().nullish(),
          name: z.string(),
          quantity: z.number().default(1),
          x: z.number(),
          y: z.number(),
          location_id: z.string().nullish(),
          picture_url: z.string().nullish(),
          // The stamp it's drawn with, and, set out on tables, where each shown one stands (centres).
          stamp_url: z.string().nullish(),
          places: z.array(z.array(z.number())).default([]),
        }),
      )
      .default([]),
    // The map's stamps, live (the operator, 2026-12-03: never flattened into the picture; they change
    // with the game), drawn over the base in sort order.
    tiles: z
      .array(
        z.object({
          id: z.string(),
          key: z.string().nullish(),
          name: z.string().nullish(),
          url: z.string(),
          // Its art as placed, when its state's art differs: drawn if the state's art won't load.
          fallback_url: z.string().nullish(),
          x: z.number(),
          y: z.number(),
          width: z.number(),
          height: z.number(),
          rotation: z.number().default(0),
          mirror_x: z.boolean().default(false),
          mirror_y: z.boolean().default(false),
          alpha: z.number().default(1),
          sort: z.number().default(0),
          state: z.string().nullish(),
          surface: z.boolean().default(false),
          is_hidden: z.boolean().default(false),
        }),
      )
      .default([]),
    // A player's view only: fog memory (#202), every cell the character has seen here and those it
    // sees now, as bitsets over the grid (./fog.ts). None for the GM's whole view.
    explored: z
      .object({
        columns: z.number(),
        rows: z.number(),
        cells: z.string(),
        visible: z.string().default(''),
      })
      .nullish(),
  }),
});
export type SceneViewData = z.infer<typeof viewSchema>['view'];
export type ViewToken = SceneViewData['tokens'][number];
export type ViewWall = SceneViewData['walls'][number];
export type ViewItem = SceneViewData['items'][number];
export type ViewTile = SceneViewData['tiles'][number];
