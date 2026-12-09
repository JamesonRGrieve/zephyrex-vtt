// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Draws a scene view on a 2D canvas, once per call: the scene's ground, its grid, walls and doors
 * (the GM's whole set, or only the doors a player's token sees), and tokens. Called on change only
 * (the view arrived, the camera moved, a token is being dragged), never in a loop, so a settled
 * scene costs no frames. Colours come from the theme tokens, so it follows light and dark.
 */
import { fogCells, type Explored } from './fog';
import { spreadDiscs, toScreen, type Camera, type Disc } from './geometry';
import type { SceneViewData, ViewItem, ViewTile, ViewToken } from './schemas';

/** A name as a chip shows it: whole up to 26 characters ("Magistrate Corwin Aldous" was cut to
 * "Magistrate Corwin…" on dev, 2026-12-03), else cut at a word with an ellipsis. */
export function shortName(name: string, most = 26): string {
  if (name.length <= most) return name;
  const cut = name.slice(0, most - 1);
  const space = cut.lastIndexOf(' ');
  return `${(space > most / 2 ? cut.slice(0, space) : cut).trimEnd()}…`;
}

export interface Palette {
  ground: string;
  grid: string;
  wall: string;
  door: string;
  ink: string;
  friendly: string;
  hostile: string;
  neutral: string;
  mine: string;
}

/** A colour a canvas accepts, whatever form the theme gives a token in: a full colour (oklch(...),
 * #hex, rgb(...)), or a bare channel list as shadcn themes store them ("240 4.8% 95.9%" for
 * hsl(), "0.97 0 0" for oklch()). An invalid fill is ignored by a canvas (it keeps black), so each
 * candidate is checked, and the fallback used when none is a colour. */
export function resolveColour(value: string, fallback: string): string {
  const raw = value.trim();
  if (!raw) return fallback;
  const supports = (candidate: string): boolean =>
    typeof CSS !== 'undefined' && typeof CSS.supports === 'function' ? CSS.supports('color', candidate) : false;
  const candidates = /^[\d.]/.test(raw) ? [`hsl(${raw})`, `oklch(${raw})`, raw] : [raw];
  return candidates.find(supports) ?? fallback;
}

function token(style: CSSStyleDeclaration, name: string, fallback: string): string {
  return resolveColour(style.getPropertyValue(name), fallback);
}

export function paletteOf(element: Element): Palette {
  const style = getComputedStyle(element);
  return {
    ground: token(style, '--muted', '#f4f4f5'),
    grid: token(style, '--border', '#d4d4d8'),
    wall: token(style, '--foreground', '#18181b'),
    door: token(style, '--chart-4', '#d97706'),
    ink: token(style, '--primary-foreground', '#ffffff'),
    friendly: token(style, '--chart-2', '#16a34a'),
    hostile: token(style, '--destructive', '#dc2626'),
    neutral: token(style, '--muted-foreground', '#71717a'),
    mine: token(style, '--primary', '#7a34f2'),
  };
}

// Pictures (a location's painting, a character's portrait), loaded once each. A picture that isn't
// loaded yet draws nothing; its load asks for one more draw (the `redraw` a caller passes).
const pictures = new Map<string, HTMLImageElement>();
const waiting = new Map<string, Set<() => void>>();
// Pictures that wouldn't load (a stamp's state art not yet on the gallery): a caller can fall back.
const failed = new Set<string>();

function picture(url: string | null | undefined, redraw?: () => void): HTMLImageElement | null {
  if (!url || typeof Image === 'undefined') return null;
  const known = pictures.get(url);
  if (known) return known.complete && known.naturalWidth > 0 ? known : null;
  const image = new Image();
  image.decoding = 'async';
  image.referrerPolicy = 'no-referrer';
  pictures.set(url, image);
  if (redraw) waiting.set(url, new Set([redraw]));
  const done = (): void => {
    for (const again of waiting.get(url) ?? []) again();
    waiting.delete(url);
  };
  image.onload = done;
  image.onerror = () => {
    failed.add(url);
    done();
  };
  image.src = url;
  return null;
}

/** An image drawn to cover a box (cropped, never stretched). */
function cover(
  context: CanvasRenderingContext2D,
  image: HTMLImageElement,
  x: number,
  y: number,
  w: number,
  h: number,
): void {
  const scale = Math.max(w / image.naturalWidth, h / image.naturalHeight);
  const sw = w / scale;
  const sh = h / scale;
  context.drawImage(image, (image.naturalWidth - sw) / 2, (image.naturalHeight - sh) / 2, sw, sh, x, y, w, h);
}

function initials(name: string | null | undefined): string {
  const words = (name ?? '?').trim().split(/\s+/);
  return (words.length > 1 ? `${words[0]![0]}${words[1]![0]}` : (words[0] ?? '?').slice(0, 2)).toUpperCase();
}

function fill(one: ViewToken, palette: Palette): string {
  if (one.mine) return palette.mine;
  if (one.disposition === 'hostile') return palette.hostile;
  if (one.disposition === 'friendly') return palette.friendly;
  return palette.neutral;
}

export interface Drag {
  id: string;
  x: number;
  y: number;
}

/** A measuring line, in scene coordinates, with its distance. */
export interface Ruler {
  from: [number, number];
  to: [number, number];
  label: string;
}

/** The smallest a token is drawn on screen, in CSS pixels (its portrait and name still read). */
export const MIN_DRAWN_RADIUS = 11;

/** A lying item's diamond: gold, unlike any disposition's colour. */
export const ITEM_FILL = '#d4a017';

/** Screen box: left, top, right, bottom. */
export type Box = [number, number, number, number];

const overlaps = (a: Box, b: Box): boolean => a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];

/** Things lying on one square, drawn as one pile (2026-12-02: twenty diamonds strewn between the
 * cast): the square's top-left, and what lies there in the view's order. */
export interface Pile {
  x: number;
  y: number;
  items: ViewItem[];
}

export function pilesOf(items: readonly ViewItem[], grid: number): Pile[] {
  const byCell = new Map<string, Pile>();
  for (const item of items) {
    const column = Math.round(item.x / grid);
    const row = Math.round(item.y / grid);
    const key = `${column}:${row}`;
    const pile = byCell.get(key);
    if (pile) pile.items.push(item);
    else byCell.set(key, { x: column * grid, y: row * grid, items: [item] });
  }
  return [...byCell.values()];
}

/** A pile's name: the one thing (with its count), else how many things lie there. */
export function pileLabel(pile: Pile): string {
  if (pile.items.length === 1) {
    const [one] = pile.items;
    const name = shortName(one!.name);
    return one!.quantity > 1 ? `${name} ×${one!.quantity}` : name;
  }
  return `${pile.items.length} things`;
}

/** A stamp's on-screen box is clear of the view: it needn't be drawn. */
function offView(x: number, y: number, w: number, h: number, size: [number, number]): boolean {
  const reach = Math.hypot(w, h) / 2;
  const cx = x + w / 2;
  const cy = y + h / 2;
  return cx + reach < 0 || cy + reach < 0 || cx - reach > size[0] || cy - reach > size[1];
}

/** The map's stamps in depth order, each turned about its centre and mirrored as placed; a hidden
 * one (only the GM is sent those) faint. */
export function drawTiles(
  context: CanvasRenderingContext2D,
  tiles: readonly ViewTile[],
  camera: Camera,
  size: [number, number],
  redraw?: () => void,
): void {
  const ordered = [...tiles].sort((a, b) => a.sort - b.sort);
  for (const one of ordered) {
    const [x, y] = toScreen(camera, one.x, one.y);
    const w = one.width * camera.zoom;
    const h = one.height * camera.zoom;
    if (w < 1 || h < 1 || offView(x, y, w, h, size)) continue;
    // A state's art that won't load falls back to the stamp as placed, rather than the stamp vanishing.
    const image =
      picture(one.url, redraw) ?? (one.fallback_url && failed.has(one.url) ? picture(one.fallback_url, redraw) : null);
    if (!image) continue;
    context.save();
    context.globalAlpha = one.alpha * (one.is_hidden ? 0.45 : 1);
    context.translate(x + w / 2, y + h / 2);
    if (one.rotation) context.rotate((one.rotation * Math.PI) / 180);
    context.scale(one.mirror_x ? -1 : 1, one.mirror_y ? -1 : 1);
    context.drawImage(image, -w / 2, -h / 2, w, h);
    context.restore();
  }
}

/** How big a thing set out on a table is drawn: under half a square, never too small to see. */
export function setOutSize(grid: number, zoom: number): number {
  return Math.max(grid * 0.45 * zoom, 10);
}

/** Things set out on the tables: each shown one as the item's stamp at its place (a small gold
 * diamond until it has art), the stack's count on its first when more are there than shown. */
function drawSetOut(
  context: CanvasRenderingContext2D,
  items: readonly ViewItem[],
  camera: Camera,
  grid: number,
  palette: Palette,
  redraw?: () => void,
): void {
  const side = setOutSize(grid, camera.zoom);
  for (const one of items) {
    const image = picture(one.stamp_url, redraw);
    (one.places ?? []).forEach((place, index) => {
      const [cx, cy] = toScreen(camera, place[0] ?? 0, place[1] ?? 0);
      context.save();
      if (image) {
        const scale = side / Math.max(image.naturalWidth, image.naturalHeight);
        const w = image.naturalWidth * scale;
        const h = image.naturalHeight * scale;
        context.drawImage(image, cx - w / 2, cy - h / 2, w, h);
      } else {
        const half = side / 3;
        context.fillStyle = ITEM_FILL;
        context.strokeStyle = palette.ink;
        context.lineWidth = 1;
        context.beginPath();
        context.moveTo(cx, cy - half);
        context.lineTo(cx + half, cy);
        context.lineTo(cx, cy + half);
        context.lineTo(cx - half, cy);
        context.closePath();
        context.fill();
        context.stroke();
      }
      if (index === 0 && one.quantity > (one.places ?? []).length && side >= 14) {
        const label = `×${one.quantity}`;
        context.font = '700 10px system-ui, sans-serif';
        const tw = context.measureText(label).width + 6;
        context.fillStyle = palette.wall;
        context.fillRect(cx + side / 2 - tw / 2, cy - side / 2 - 7, tw, 13);
        context.fillStyle = palette.ground;
        context.textAlign = 'center';
        context.textBaseline = 'middle';
        context.fillText(label, cx + side / 2, cy - side / 2 - 0.5);
      }
      context.restore();
    });
  }
}

/** Where a band of ``height`` (screen px, centred on its returned middle) sits clear of every box,
 * between ``top`` and ``bottom`` and ``left`` to ``right`` wide: the clear spot nearest ``prefer``,
 * else null (no clear band on screen). */
export function clearBand(
  boxes: readonly Box[],
  left: number,
  right: number,
  top: number,
  bottom: number,
  height: number,
  prefer: number,
): number | null {
  const spots: number[] = [];
  for (let middle = top + height / 2; middle <= bottom - height / 2; middle += 4) spots.push(middle);
  spots.sort((a, b) => Math.abs(a - prefer) - Math.abs(b - prefer));
  return (
    spots.find((middle) => !boxes.some((box) => overlaps(box, [left, middle - height / 2, right, middle + height / 2]))) ??
    null
  );
}

/** Fog's darkness: the same in light and dark themes, as the dark it stands for is. */
export const FOG_FILL = '#09090b';
export const FOG_UNSEEN_ALPHA = 0.94;
export const FOG_REMEMBERED_ALPHA = 0.5;

/** Fog memory (#202) over a player's view: cells never seen near black, cells seen before but not now
 * dimmed, the cells in sight clear. Only the cells on screen are drawn, one path per shade. */
export function drawFog(
  context: CanvasRenderingContext2D,
  explored: Explored,
  grid: number,
  camera: Camera,
  size: [number, number],
): void {
  const cell = grid * camera.zoom;
  if (cell <= 0) return;
  const [left, top] = toScreen(camera, 0, 0);
  const first = Math.floor(-left / cell);
  const last = Math.floor((size[0] - left) / cell);
  const upper = Math.floor(-top / cell);
  const lower = Math.floor((size[1] - top) / cell);
  const { unseen, remembered } = fogCells(explored, first, last, upper, lower);
  context.fillStyle = FOG_FILL;
  for (const [cells, alpha] of [
    [unseen, FOG_UNSEEN_ALPHA],
    [remembered, FOG_REMEMBERED_ALPHA],
  ] as const) {
    if (cells.length === 0) continue;
    context.globalAlpha = alpha;
    context.beginPath();
    // A hair over a cell, so neighbours meet with no seam between them.
    for (const [column, row] of cells) {
      context.rect(left + column * cell - 0.25, top + row * cell - 0.25, cell + 0.5, cell + 0.5);
    }
    context.fill();
  }
  context.globalAlpha = 1;
}

export function drawScene(
  context: CanvasRenderingContext2D,
  view: SceneViewData,
  camera: Camera,
  size: [number, number],
  palette: Palette,
  drag: Drag | null = null,
  selected: string | null = null,
  redraw?: () => void,
  ruler: Ruler | null = null,
): Disc[] {
  const [width, height] = size;
  const grid = view.grid_size;
  context.clearRect(0, 0, width, height);
  const sceneWidth = view.width ?? 40 * grid;
  const sceneHeight = view.height ?? 30 * grid;
  const [left, top] = toScreen(camera, 0, 0);
  context.fillStyle = view.background_color ?? palette.ground;
  context.fillRect(left, top, sceneWidth * camera.zoom, sceneHeight * camera.zoom);
  // The scene's battlemap art (never a place's illustration), drawn to the scene exactly: walls,
  // doors and stamps are in its pixels, so a crop would set them off the art (the Leaning Lantern's
  // cellar, its top wall cut off, dev 2026-12-03). A little dimmed so the grid and tokens read over it.
  const backdrop = picture(view.background_url, redraw);
  if (backdrop) {
    context.globalAlpha = 0.85;
    context.drawImage(backdrop, left, top, sceneWidth * camera.zoom, sceneHeight * camera.zoom);
    context.globalAlpha = 1;
  }
  // The map's stamps over it, live and in depth order (the operator, 2026-12-03: never flattened
  // into the picture; a stamp's state changes its art, or takes it off the map).
  drawTiles(context, view.tiles ?? [], camera, size, redraw);
  // The grid, only where it's visible and only when cells are big enough to read.
  if (grid * camera.zoom >= 8) {
    // Over map art the grid is a faint guide, not a second picture on top of it.
    context.strokeStyle = backdrop ? palette.wall : palette.grid;
    context.globalAlpha = backdrop ? 0.14 : 1;
    context.lineWidth = 1;
    context.beginPath();
    for (let x = 0; x <= sceneWidth; x += grid) {
      const [sx] = toScreen(camera, x, 0);
      if (sx < 0 || sx > width) continue;
      context.moveTo(sx + 0.5, Math.max(top, 0));
      context.lineTo(sx + 0.5, Math.min(top + sceneHeight * camera.zoom, height));
    }
    for (let y = 0; y <= sceneHeight; y += grid) {
      const [, sy] = toScreen(camera, 0, y);
      if (sy < 0 || sy > height) continue;
      context.moveTo(Math.max(left, 0), sy + 0.5);
      context.lineTo(Math.min(left + sceneWidth * camera.zoom, width), sy + 0.5);
    }
    context.stroke();
    context.globalAlpha = 1;
  }
  if (view.explored) drawFog(context, view.explored, grid, camera, size);

  // Each name chip drawn so far, so the next steps aside rather than covering one (left, top, right, bottom).
  const chips: [number, number, number, number][] = [];
  const hits = (box: [number, number, number, number]): boolean =>
    chips.some(([l, t, r, b]) => box[0] < r && box[2] > l && box[1] < b && box[3] > t);
  // Every token's disc on screen, so a name chip covers no one else's face; spread apart where
  // they'd overlap (a far-out zoom: a whole town on a phone), each drawn where it ends up.
  const exact = view.tokens.map((one) => {
    const at = drag && drag.id === one.id ? drag : one;
    const [x, y] = toScreen(camera, at.x, at.y);
    const w = one.width * grid * camera.zoom;
    const h = one.height * grid * camera.zoom;
    return { id: one.id, cx: x + w / 2, cy: y + h / 2, r: Math.max(Math.min(w, h) / 2 - 2, MIN_DRAWN_RADIUS) };
  });
  const discs = spreadDiscs(exact);
  const drawnAt = new Map(discs.map((disc) => [disc.id, disc]));
  const exactAt = new Map(exact.map((disc) => [disc.id, disc]));
  // Every pile of things on screen: its diamond's centre and half-size.
  const half = Math.max((grid * camera.zoom) / 4, 7);
  const lying = (view.items ?? []).filter((one) => (one.places ?? []).length === 0);
  const setOut = (view.items ?? []).filter((one) => (one.places ?? []).length > 0);
  const piles = pilesOf(lying, grid).map((pile) => {
    const [ix, iy] = toScreen(camera, pile.x + grid / 2, pile.y + grid / 2);
    return { ...pile, ix, iy };
  });
  const pileBoxes: Box[] = piles.map(({ ix, iy }) => [ix - half - 6, iy - half - 6, ix + half + 6, iy + half + 2]);
  // A name covers no one else's face and no pile (2026-12-02: names lay across the diamonds).
  const coversDisc = (box: Box, id: string, facesOnly = false): boolean =>
    discs.some(
      (d) => d.id !== id && box[0] < d.cx + d.r && box[2] > d.cx - d.r && box[1] < d.cy + d.r && box[3] > d.cy - d.r,
    ) ||
    (!facesOnly && pileBoxes.some((pile) => overlaps(box, pile)));
  if (view.name && !backdrop) {
    // No map art: the place, named large across what's on screen (operator, 2026-11-24: never a
    // bare grid), sized to fit the visible part of the scene, with a line saying there's no map yet;
    // on the band nearest the top third that no one and nothing stands in (2026-12-02: the cast
    // stood on the name), and no name chip is laid over it.
    const visibleLeft = Math.max(left, 0);
    const visibleRight = Math.min(left + sceneWidth * camera.zoom, width);
    const visibleTop = Math.max(top, 0);
    const visibleBottom = Math.min(top + sceneHeight * camera.zoom, height);
    if (visibleRight > visibleLeft && visibleBottom > visibleTop) {
      const span = visibleRight - visibleLeft;
      const middleX = (visibleLeft + visibleRight) / 2;
      let big = Math.max(16, Math.min(40, span / 10));
      context.font = `700 ${Math.round(big)}px system-ui, sans-serif`;
      let wide = context.measureText(view.name).width;
      if (wide > span * 0.9) {
        big = Math.max(12, (big * span * 0.9) / wide);
        wide = Math.min(wide, span * 0.9);
      }
      // The name and the line under it, as one band: from the name's top to the line's bottom.
      const band = big * 0.9 + big / 2 + 10;
      const bandLeft = middleX - Math.max(wide, 160) / 2;
      const bandRight = middleX + Math.max(wide, 160) / 2;
      const obstacles: Box[] = [
        ...discs.map((d): Box => [d.cx - d.r, d.cy - d.r - 2, d.cx + d.r, d.cy + d.r + 17]),
        ...pileBoxes,
      ];
      const clear = clearBand(
        obstacles,
        bandLeft,
        bandRight,
        visibleTop + 4,
        visibleBottom - 4,
        band,
        visibleTop + (visibleBottom - visibleTop) * 0.3,
      );
      const bandMiddle = clear ?? visibleTop + 4 + band / 2;
      const middleY = bandMiddle - band / 2 + big / 2;
      if (clear !== null) chips.push([bandLeft, bandMiddle - band / 2, bandRight, bandMiddle + band / 2]);
      context.fillStyle = palette.neutral;
      context.globalAlpha = 0.55;
      context.font = `700 ${Math.round(big)}px system-ui, sans-serif`;
      context.textAlign = 'center';
      context.textBaseline = 'middle';
      context.fillText(view.name, middleX, middleY);
      context.font = '500 13px system-ui, sans-serif';
      context.fillText('No map of this place yet', middleX, middleY + big * 0.9);
      context.globalAlpha = 1;
    }
  }

  for (const wall of view.walls) {
    const door = wall.door_type && wall.door_type !== 'none';
    // Map art draws its own walls: over it only the doors show (they open and shut); a map with no
    // art is its walls (operator, 2026-11-24: traced walls in black over the art buried it).
    if (backdrop && !door) continue;
    context.strokeStyle = door ? palette.door : palette.wall;
    context.lineWidth = door ? 5 : 3;
    context.setLineDash(door && wall.door_state === 'open' ? [6, 6] : []);
    context.beginPath();
    wall.points.forEach(([x, y], index) => {
      const [sx, sy] = toScreen(camera, x ?? 0, y ?? 0);
      if (index === 0) context.moveTo(sx, sy);
      else context.lineTo(sx, sy);
    });
    context.stroke();
  }
  context.setLineDash([]);

  // Things set out on the tables, as their stamps (the operator, 2026-12-03); one with no art yet as
  // a small diamond where it stands.
  drawSetOut(context, setOut, camera, grid, palette, redraw);

  // Things lying here, under the tokens: one gold diamond per square, readable at any zoom, with
  // how many lie there when it's more than one.
  for (const pile of piles) {
    const { ix, iy } = pile;
    context.save();
    context.fillStyle = ITEM_FILL;
    context.strokeStyle = palette.ink;
    context.lineWidth = 1.5;
    context.beginPath();
    context.moveTo(ix, iy - half);
    context.lineTo(ix + half, iy);
    context.lineTo(ix, iy + half);
    context.lineTo(ix - half, iy);
    context.closePath();
    context.fill();
    context.stroke();
    if (pile.items.length > 1) {
      context.fillStyle = palette.wall;
      context.beginPath();
      context.arc(ix + half * 0.8, iy - half * 0.8, 8, 0, Math.PI * 2);
      context.fill();
      context.fillStyle = palette.ground;
      context.font = '700 10px system-ui, sans-serif';
      context.textAlign = 'center';
      context.textBaseline = 'middle';
      context.fillText(String(pile.items.length), ix + half * 0.8, iy - half * 0.8 + 0.5);
    }
    context.restore();
  }

  for (const one of view.tokens) {
    const at = drag && drag.id === one.id ? drag : one;
    let [sx, sy] = toScreen(camera, at.x, at.y);
    const w = one.width * grid * camera.zoom;
    const h = one.height * grid * camera.zoom;
    // Never smaller on screen than a readable disc (operator, 2026-11-24: on a whole town the cast
    // were 7 px dots with no faces or names); taps already reach 44 px around (MIN_TARGET).
    const radius = Math.max(Math.min(w, h) / 2 - 2, MIN_DRAWN_RADIUS);
    // Where the disc is drawn: spread from its square when it would cover a neighbour, with a fine
    // line back to the square it stands on so the board stays exact.
    const disc = drawnAt.get(one.id);
    const truth = exactAt.get(one.id);
    const dx = disc && truth ? disc.cx - truth.cx : 0;
    const dy = disc && truth ? disc.cy - truth.cy : 0;
    sx += dx;
    sy += dy;
    if (truth && Math.hypot(dx, dy) > 2) {
      context.save();
      context.globalAlpha = 0.8;
      context.strokeStyle = fill(one, palette);
      context.lineWidth = 1.5;
      context.beginPath();
      context.moveTo(truth.cx, truth.cy);
      context.lineTo(sx + w / 2, sy + h / 2);
      context.stroke();
      context.beginPath();
      context.arc(truth.cx, truth.cy, 2.5, 0, Math.PI * 2);
      context.fillStyle = fill(one, palette);
      context.fill();
      context.restore();
    }
    context.globalAlpha = one.is_hidden ? 0.45 : 1;
    context.fillStyle = fill(one, palette);
    context.beginPath();
    context.arc(sx + w / 2, sy + h / 2, Math.max(radius, 2), 0, Math.PI * 2);
    context.fill();
    const portrait = radius >= 8 ? picture(one.picture_url, redraw) : null;
    if (portrait) {
      // The portrait inside a ring of the token's colour (whose it is: yours, friend, foe).
      context.save();
      context.beginPath();
      context.arc(sx + w / 2, sy + h / 2, Math.max(radius - 3, 2), 0, Math.PI * 2);
      context.clip();
      cover(context, portrait, sx + w / 2 - radius, sy + h / 2 - radius, radius * 2, radius * 2);
      context.restore();
    }
    if (one.is_hidden) {
      context.setLineDash([4, 4]);
      context.strokeStyle = palette.wall;
      context.stroke();
      context.setLineDash([]);
    }
    if (radius >= 10 && !portrait) {
      context.fillStyle = palette.ink;
      context.font = `600 ${Math.round(radius * 0.8)}px system-ui, sans-serif`;
      context.textAlign = 'center';
      context.textBaseline = 'middle';
      context.fillText(initials(one.name), sx + w / 2, sy + h / 2);
    }
    if (one.id !== selected && radius >= 8 && one.name) {
      // Every token's name under it (operator, 2026-11-24), on a faint chip so it reads over art.
      context.font = '600 11px system-ui, sans-serif';
      const label = shortName(one.name);
      const textWidth = context.measureText(label).width;
      // Below the token, else above, right or left: the first place that covers no other name or
      // face (operator, 2026-11-24: names lay across neighbours in a cluster). With none clear,
      // the name waits for the token to be selected; its face or initials still say who it is.
      const cx = sx + w / 2;
      const cy = sy + h / 2;
      const chipW = textWidth + 8;
      // Kept inside the canvas: a name at the edge of the view slides in rather than being cut off.
      const inside = ([x, y]: [number, number]): [number, number] => [
        Math.min(Math.max(x, 2), Math.max(2, width - chipW - 2)),
        Math.min(Math.max(y, 2), Math.max(2, height - 17)),
      ];
      const places: [number, number][] = (
        [
          [cx - chipW / 2, cy + radius + 2],
          [cx - chipW / 2, cy - radius - 17],
          [cx + radius + 3, cy - 7.5],
          [cx - radius - 3 - chipW, cy - 7.5],
        ] as [number, number][]
      ).map(inside);
      // Its own face counts too: a name slid in from the edge of the view lands on it (2026-12-02).
      // A token off the view has no name on it: a clamped name would sit beside someone else.
      const onScreen = cx >= 0 && cx <= width && cy >= 0 && cy <= height;
      const spot = !onScreen
        ? undefined
        : places.find(([x, y]) => !hits([x, y, x + chipW, y + 15]) && !coversDisc([x, y, x + chipW, y + 15], ''));
      if (spot) {
        const [chipX, chipY] = spot;
        chips.push([chipX, chipY, chipX + chipW, chipY + 15]);
        context.globalAlpha = one.is_hidden ? 0.45 : 0.85;
        context.fillStyle = palette.ground;
        context.beginPath();
        context.roundRect?.(chipX, chipY, chipW, 15, 4);
        context.fill();
        context.fillStyle = palette.wall;
        context.textAlign = 'center';
        context.textBaseline = 'middle';
        context.fillText(label, chipX + chipW / 2, chipY + 8);
      }
    }
    context.globalAlpha = 1;
    if (one.id === selected) {
      // Selected: a ring and the name in a chip above, readable at any zoom.
      context.strokeStyle = palette.mine;
      context.lineWidth = 3;
      context.beginPath();
      context.arc(sx + w / 2, sy + h / 2, Math.max(radius, 2) + 4, 0, Math.PI * 2);
      context.stroke();
      const label = one.name ?? 'Token';
      context.font = '600 13px system-ui, sans-serif';
      const textWidth = context.measureText(label).width;
      const chipX = sx + w / 2 - textWidth / 2 - 8;
      const chipY = sy + h / 2 - radius - 30;
      context.fillStyle = palette.wall;
      context.beginPath();
      context.roundRect?.(chipX, chipY, textWidth + 16, 22, 11);
      context.fill();
      context.fillStyle = palette.ground;
      context.textAlign = 'center';
      context.textBaseline = 'middle';
      context.fillText(label, sx + w / 2, chipY + 11);
    }
  }
  // Each pile's name, where it covers no name, face or other pile; else it waits (the Loot panel
  // and the pile's menu list what lies there).
  for (const pile of piles) {
    const { ix, iy } = pile;
    if (ix < 0 || ix > width || iy < 0 || iy > height) continue;
    context.font = '600 11px system-ui, sans-serif';
    const label = pileLabel(pile);
    const chipW = context.measureText(label).width + 8;
    const places: [number, number][] = [
      [ix - chipW / 2, iy + half + 3],
      [ix - chipW / 2, iy - half - 18],
      [ix + half + 4, iy - 7.5],
      [ix - half - 4 - chipW, iy - 7.5],
    ];
    // Clear of every name, every face and every other pile (its own diamond is beside it).
    const spot = places.find(([x, y]) => {
      const box: Box = [x, y, x + chipW, y + 15];
      const others = piles.some(
        (other) => other !== pile && overlaps(box, [other.ix - half, other.iy - half, other.ix + half, other.iy + half]),
      );
      return (
        x >= 0 && y >= 0 && x + chipW <= width && y + 15 <= height && !hits(box) && !others && !coversDisc(box, '', true)
      );
    });
    if (!spot) continue;
    const [chipX, chipY] = spot;
    chips.push([chipX, chipY, chipX + chipW, chipY + 15]);
    context.globalAlpha = 0.85;
    context.fillStyle = palette.ground;
    context.beginPath();
    context.roundRect?.(chipX, chipY, chipW, 15, 4);
    context.fill();
    context.globalAlpha = 1;
    context.fillStyle = palette.wall;
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.fillText(label, chipX + chipW / 2, chipY + 8);
  }
  if (ruler) {
    const [ax, ay] = toScreen(camera, ruler.from[0], ruler.from[1]);
    const [bx, by] = toScreen(camera, ruler.to[0], ruler.to[1]);
    context.setLineDash([]);
    context.strokeStyle = palette.door;
    context.lineWidth = 3;
    context.beginPath();
    context.moveTo(ax, ay);
    context.lineTo(bx, by);
    context.stroke();
    context.font = '600 14px sans-serif';
    const text = ruler.label;
    const width = context.measureText(text).width + 12;
    context.fillStyle = palette.wall;
    context.fillRect(bx + 8, by - 26, width, 22);
    context.fillStyle = palette.ground;
    context.fillText(text, bx + 14, by - 10);
  }
  return discs;
}
