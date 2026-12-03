// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from 'vitest';
import { clearBand, pileLabel, pilesOf, shortName, type Box } from './render';

const item = (id: string, x: number, y: number, quantity = 1) => ({
  id,
  item_id: null,
  name: id,
  quantity,
  x,
  y,
  location_id: null,
  places: [] as number[][],
});

describe('pilesOf', () => {
  it('draws the things on one square as one pile, in the view order', () => {
    const piles = pilesOf([item('Tankard', 300, 200), item('Dice', 300, 200), item('Rope', 500, 200)], 100);
    expect(piles.map((pile) => [pile.x, pile.y, pile.items.map((one) => one.id)])).toEqual([
      [300, 200, ['Tankard', 'Dice']],
      [500, 200, ['Rope']],
    ]);
  });
});

describe('pileLabel', () => {
  it('names one thing with its count, and a pile by how many things lie there', () => {
    expect(pileLabel({ x: 0, y: 0, items: [item('Arrows', 0, 0, 20)] })).toBe('Arrows ×20');
    expect(pileLabel({ x: 0, y: 0, items: [item('Key', 0, 0)] })).toBe('Key');
    expect(pileLabel({ x: 0, y: 0, items: [item('Key', 0, 0), item('Rope', 0, 0)] })).toBe('2 things');
  });
});

describe('clearBand', () => {
  it('moves the band off what stands at the preferred spot, to the nearest clear one', () => {
    const tokens: Box[] = [[100, 80, 140, 160]];
    const middle = clearBand(tokens, 0, 400, 0, 300, 40, 130);
    expect(middle).not.toBeNull();
    expect(middle! + 20 <= 80 || middle! - 20 >= 160).toBe(true);
    expect(middle).toBe(180);
  });

  it('keeps the preferred spot when nothing is there, and gives null when nowhere is clear', () => {
    expect(clearBand([], 0, 400, 0, 300, 40, 120)).toBe(120);
    expect(clearBand([[0, 0, 400, 300]], 0, 400, 0, 300, 40, 120)).toBeNull();
  });
});

describe('shortName', () => {
  it('keeps a name whole up to 26 characters', () => {
    expect(shortName('Magistrate Corwin Aldous')).toBe('Magistrate Corwin Aldous');
  });

  it('cuts a longer one at a word, with an ellipsis', () => {
    expect(shortName('Sister Maelis Varn of the Lantern Road')).toBe('Sister Maelis Varn of…');
    expect(shortName('Abcdefghijklmnopqrstuvwxyzabcdef')).toBe('Abcdefghijklmnopqrstuvwxy…');
  });
});
