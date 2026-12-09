// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from 'vitest';
import { bitsOf, fogCells, isSet } from './fog';

// A 5 by 3 grid; (0, 0) is bit 0 and (2, 1) bit 7, both in byte 0; (4, 2) is bit 14: byte 1, bit 6.
const base64 = (...bytes: number[]): string => btoa(String.fromCharCode(...bytes));

describe('isSet', () => {
  it('reads a cell row-major, the lowest bit first, as the server writes it (Fog.py)', () => {
    const bits = bitsOf(base64(0b10000001, 0b01000000));
    expect([isSet(bits, 5, 0, 0), isSet(bits, 5, 2, 1), isSet(bits, 5, 4, 2)]).toEqual([true, true, true]);
    expect([isSet(bits, 5, 1, 0), isSet(bits, 5, 3, 2)]).toEqual([false, false]);
  });

  it('reads an empty or unreadable bitset as nothing seen', () => {
    expect(isSet(bitsOf(''), 5, 0, 0)).toBe(false);
    expect(isSet(bitsOf('not base64!'), 5, 0, 0)).toBe(false);
  });
});

describe('fogCells', () => {
  const explored = { columns: 5, rows: 3, cells: base64(0b10000001, 0b01000000), visible: base64(0b00000001) };

  it('gives the cells never seen, and those seen before but not now', () => {
    const fog = fogCells(explored, 0, 4, 0, 2);
    expect(fog.remembered).toEqual([
      [2, 1],
      [4, 2],
    ]);
    expect(fog.unseen).toHaveLength(15 - 3);
    expect(fog.unseen).not.toContainEqual([0, 0]);
  });

  it('keeps to the range asked for and to the grid', () => {
    expect(fogCells(explored, 3, 9, 2, 9)).toEqual({ unseen: [[3, 2]], remembered: [[4, 2]] });
  });
});
