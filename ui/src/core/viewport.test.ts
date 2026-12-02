import { describe, expect, it } from 'vitest';
import { clampView, distanceToPolylines, distanceToSegment, fitView, imageToScreen, MAX_SCALE, panBy, screenToImage, zoomAt } from './viewport';

const image = { width: 4000, height: 2000 };
const view = { width: 820, height: 600 };

describe('viewport', () => {
  it('fits the image centred with a margin', () => {
    const v = fitView(image, view, 10);
    expect(v.scale).toBeCloseTo(0.2);
    expect(v.tx).toBeCloseTo(10);
    expect(v.ty).toBeCloseTo(100);
    expect(fitView({ width: 0, height: 0 }, view)).toEqual({ scale: 1, tx: 0, ty: 0 });
  });

  it('maps between screen and image with sub-pixel precision', () => {
    const v = { scale: 8, tx: -100, ty: 40 };
    const p = screenToImage(v, 103, 45);
    expect(p[0]).toBeCloseTo(25.375);
    expect(p[1]).toBeCloseTo(0.625);
    const s = imageToScreen(v, p);
    expect(s[0]).toBeCloseTo(103);
    expect(s[1]).toBeCloseTo(45);
  });

  it('zooms about the cursor', () => {
    const v = fitView(image, view, 10);
    const before = screenToImage(v, 300, 250);
    const zoomed = zoomAt(v, 300, 250, 3, image, view);
    expect(zoomed.scale).toBeCloseTo(0.6);
    const after = screenToImage(zoomed, 300, 250);
    expect(after[0]).toBeCloseTo(before[0]);
    expect(after[1]).toBeCloseTo(before[1]);
  });

  it('limits the zoom range', () => {
    const v = fitView(image, view, 10);
    expect(zoomAt(v, 0, 0, 1e9, image, view).scale).toBe(MAX_SCALE);
    expect(zoomAt(v, 0, 0, 1e-9, image, view).scale).toBeCloseTo(fitView(image, view).scale * 0.5);
  });

  it('keeps part of the image in view when panning', () => {
    const v = fitView(image, view, 10);
    const far = panBy(v, 1e6, -1e6, image, view);
    expect(far.tx).toBe(view.width - 48);
    expect(far.ty).toBeCloseTo(48 - image.height * v.scale);
    expect(clampView(v, image, view)).toBe(v); // unchanged object when already fine
  });

  it('measures distances to segments and polylines', () => {
    expect(distanceToSegment([0, 5], [-10, 0], [10, 0])).toBe(5);
    expect(distanceToSegment([13, 4], [-10, 0], [10, 0])).toBe(5);
    expect(distanceToSegment([3, 4], [0, 0], [0, 0])).toBe(5);
    expect(distanceToPolylines([0, 2], [[[-5, 0], [5, 0]], [[0, 1]]])).toBe(1);
    expect(distanceToPolylines([0, 0], [])).toBe(Infinity);
  });
});
