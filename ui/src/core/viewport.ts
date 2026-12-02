// Pan/zoom transform of the frame canvas: screen = image · scale + (tx, ty). Pure math.
import type { Pixel } from './api-types';

export interface ViewTransform {
  scale: number;
  tx: number;
  ty: number;
}
export interface Size {
  width: number;
  height: number;
}

export const MIN_SCALE_FACTOR = 0.5; // relative to "fit"
export const MAX_SCALE = 64; // screen pixels per image pixel

export function fitView(image: Size, view: Size, margin = 8): ViewTransform {
  if (image.width <= 0 || image.height <= 0 || view.width <= 0 || view.height <= 0) return { scale: 1, tx: 0, ty: 0 };
  const scale = Math.min((view.width - 2 * margin) / image.width, (view.height - 2 * margin) / image.height);
  const s = scale > 0 ? scale : 1;
  return { scale: s, tx: (view.width - image.width * s) / 2, ty: (view.height - image.height * s) / 2 };
}

export const screenToImage = (v: ViewTransform, x: number, y: number): Pixel => [(x - v.tx) / v.scale, (y - v.ty) / v.scale];
export const imageToScreen = (v: ViewTransform, p: Pixel): Pixel => [p[0] * v.scale + v.tx, p[1] * v.scale + v.ty];

/** Keep at least `keep` screen pixels of the image inside the view. */
export function clampView(v: ViewTransform, image: Size, view: Size, keep = 48): ViewTransform {
  const w = image.width * v.scale;
  const h = image.height * v.scale;
  const tx = Math.min(view.width - keep, Math.max(keep - w, v.tx));
  const ty = Math.min(view.height - keep, Math.max(keep - h, v.ty));
  return tx === v.tx && ty === v.ty ? v : { scale: v.scale, tx, ty };
}

/** Zoom by `factor` keeping the image point under screen position (sx, sy) fixed. */
export function zoomAt(v: ViewTransform, sx: number, sy: number, factor: number, image: Size, view: Size): ViewTransform {
  const fit = fitView(image, view).scale;
  const min = Math.min(fit * MIN_SCALE_FACTOR, MAX_SCALE);
  const scale = Math.min(MAX_SCALE, Math.max(min, v.scale * factor));
  const [ix, iy] = screenToImage(v, sx, sy);
  return clampView({ scale, tx: sx - ix * scale, ty: sy - iy * scale }, image, view);
}

export function panBy(v: ViewTransform, dx: number, dy: number, image: Size, view: Size): ViewTransform {
  return clampView({ scale: v.scale, tx: v.tx + dx, ty: v.ty + dy }, image, view);
}

/** Distance from point p to segment a-b. */
export function distanceToSegment(p: Pixel, a: Pixel, b: Pixel): number {
  const abx = b[0] - a[0];
  const aby = b[1] - a[1];
  const len2 = abx * abx + aby * aby;
  const t = len2 > 0 ? Math.max(0, Math.min(1, ((p[0] - a[0]) * abx + (p[1] - a[1]) * aby) / len2)) : 0;
  return Math.hypot(p[0] - (a[0] + t * abx), p[1] - (a[1] + t * aby));
}

/** Distance from p to the nearest of the polylines (Infinity when there are none). */
export function distanceToPolylines(p: Pixel, polylines: Pixel[][]): number {
  let best = Infinity;
  for (const line of polylines) {
    if (line.length === 1 && line[0]) best = Math.min(best, Math.hypot(p[0] - line[0][0], p[1] - line[0][1]));
    for (let i = 1; i < line.length; i++) {
      const a = line[i - 1];
      const b = line[i];
      if (a && b) best = Math.min(best, distanceToSegment(p, a, b));
    }
  }
  return best;
}
