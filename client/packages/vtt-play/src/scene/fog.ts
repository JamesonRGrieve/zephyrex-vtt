// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Fog memory as the scene view sends it (server/extensions/rpg_scene: ExploredOut, Fog.py): bitsets
 * over the scene's grid in base64. Cell (c, r) is bit r * columns + c: byte bit >> 3, bit bit & 7 from
 * the lowest. `cells` is everything the character has seen there; `visible` what it sees now.
 */

export interface Explored {
  columns: number;
  rows: number;
  cells: string;
  visible?: string | null;
}

/** The bytes of a base64 bitset; none for an empty or unreadable one. */
export function bitsOf(base64: string | null | undefined): Uint8Array {
  if (!base64) return new Uint8Array(0);
  try {
    const text = atob(base64);
    const bytes = new Uint8Array(text.length);
    for (let index = 0; index < text.length; index += 1) bytes[index] = text.charCodeAt(index);
    return bytes;
  } catch {
    return new Uint8Array(0);
  }
}

export function isSet(bits: Uint8Array, columns: number, column: number, row: number): boolean {
  const index = row * columns + column;
  const byte = bits[index >> 3];
  return byte !== undefined && ((byte >> (index & 7)) & 1) === 1;
}

export interface FogCells {
  /** Never seen: drawn dark. */
  unseen: [number, number][];
  /** Seen before, not now: drawn dimmed. */
  remembered: [number, number][];
}

/** The fogged cells among columns first..last and rows top..bottom (clamped to the grid). */
export function fogCells(explored: Explored, first: number, last: number, top: number, bottom: number): FogCells {
  const seen = bitsOf(explored.cells);
  const now = bitsOf(explored.visible);
  const out: FogCells = { unseen: [], remembered: [] };
  for (let row = Math.max(0, top); row <= Math.min(explored.rows - 1, bottom); row += 1) {
    for (let column = Math.max(0, first); column <= Math.min(explored.columns - 1, last); column += 1) {
      if (!isSet(seen, explored.columns, column, row)) out.unseen.push([column, row]);
      else if (!isSet(now, explored.columns, column, row)) out.remembered.push([column, row]);
    }
  }
  return out;
}
