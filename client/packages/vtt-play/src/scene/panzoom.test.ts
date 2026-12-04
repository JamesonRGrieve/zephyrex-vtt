// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from 'vitest';
import { clampView, FIT, MAX_ZOOM, onBox, panBy, pinched, zoomAbout } from './panzoom';

describe('pan and zoom of the area map', () => {
  it('keeps the whole map at its fit, and never zooms out past it', () => {
    expect(clampView({ zoom: 0.5, fx: 0.3, fy: -2 })).toEqual(FIT);
    expect(clampView({ zoom: 9, fx: 0, fy: 0 }).zoom).toBe(MAX_ZOOM);
  });

  it('zooms about a point, which stays put', () => {
    const view = zoomAbout(FIT, 2, 0.25, 0.75);
    expect(view.zoom).toBe(2);
    const [x, y] = onBox(view, 0.25, 0.75);
    expect(x).toBeCloseTo(0.25, 6);
    expect(y).toBeCloseTo(0.75, 6);
  });

  it('pans a zoomed map, held so no gap shows', () => {
    const zoomed = zoomAbout(FIT, 2, 0.5, 0.5);
    expect(panBy(zoomed, 0.1, 0).fx).toBeCloseTo(-0.4, 6);
    expect(panBy(zoomed, 5, 5)).toEqual({ zoom: 2, fx: 0, fy: 0 });
    expect(panBy(FIT, 0.2, 0.2)).toEqual(FIT);
  });

  it('pinches: the map point under the fingers follows their midpoint as they spread', () => {
    const view = pinched(FIT, [0.4, 0.5], 100, [0.45, 0.5], 300);
    expect(view.zoom).toBe(3);
    const [x, y] = onBox(view, 0.4, 0.5);
    expect(x).toBeCloseTo(0.45, 6);
    expect(y).toBeCloseTo(0.5, 6);
    expect(pinched(view, [0.5, 0.5], 300, [0.5, 0.5], 100).zoom).toBe(1);
  });
});
