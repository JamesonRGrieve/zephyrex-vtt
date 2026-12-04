// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Pan and zoom for a map laid out in fractions of its box (the area map's art and group tokens;
 * operator, 2026-12-04: "Pinch to zoom also doesn't seem to work on the area map?"). Pure: a view is
 * the zoom and where the content's top-left sits, both in fractions of the box, so a token at (x, y)
 * of the map shows at (fx + x × zoom, fy + y × zoom) of the box.
 */

export interface PanZoom {
  zoom: number;
  fx: number;
  fy: number;
}

export const FIT: PanZoom = { zoom: 1, fx: 0, fy: 0 };
export const MAX_ZOOM = 4;

/** Held to the box: no closer than MAX_ZOOM, no further than the whole map, never leaving a gap. */
export function clampView(view: PanZoom): PanZoom {
  const zoom = Math.min(MAX_ZOOM, Math.max(1, view.zoom));
  return {
    zoom,
    fx: Math.min(0, Math.max(1 - zoom, view.fx)),
    fy: Math.min(0, Math.max(1 - zoom, view.fy)),
  };
}

/** Where a map point shows in the box. */
export function onBox(view: PanZoom, x: number, y: number): [number, number] {
  return [view.fx + x * view.zoom, view.fy + y * view.zoom];
}

/** Zoomed by `factor` about a point of the box (fractions), which stays where it is. */
export function zoomAbout(view: PanZoom, factor: number, mx: number, my: number): PanZoom {
  const zoom = Math.min(MAX_ZOOM, Math.max(1, view.zoom * factor));
  const cx = (mx - view.fx) / view.zoom;
  const cy = (my - view.fy) / view.zoom;
  return clampView({ zoom, fx: mx - cx * zoom, fy: my - cy * zoom });
}

/** Moved by a drag (fractions of the box). */
export function panBy(view: PanZoom, dx: number, dy: number): PanZoom {
  return clampView({ ...view, fx: view.fx + dx, fy: view.fy + dy });
}

/** Two fingers: the view the pinch started from, its midpoint and spread then and now (box
 * fractions; the spread in any one unit). The map point under the first midpoint follows the
 * fingers' midpoint, scaled by how far they've spread. */
export function pinched(
  start: PanZoom,
  from: [number, number],
  spreadFrom: number,
  to: [number, number],
  spreadTo: number,
): PanZoom {
  if (spreadFrom <= 0) return start;
  const zoom = Math.min(MAX_ZOOM, Math.max(1, start.zoom * (spreadTo / spreadFrom)));
  const cx = (from[0] - start.fx) / start.zoom;
  const cy = (from[1] - start.fy) / start.zoom;
  return clampView({ zoom, fx: to[0] - cx * zoom, fy: to[1] - cy * zoom });
}
