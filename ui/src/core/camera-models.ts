// Camera models: project(bearing) -> pixel and unproject(pixel) -> bearing (contracts/README.md §1).
// Adding a model = one registerCameraModel call (+ fixture rows in contracts/fixtures/camera_models).
import type { CameraModelParams, Pixel } from './api-types';
import { normalize, type Vec3 } from './math';

export interface CameraModel {
  readonly type: string;
  readonly width: number;
  readonly height: number;
  /** Pixel of a bearing (need not be unit length); null when the model cannot see it. */
  project(bearing: Vec3): Pixel | null;
  /** Unit bearing in the camera frame (x right, y down, z forward). */
  unproject(pixel: Pixel): Vec3;
}

export interface CameraModelDef {
  type: string;
  label: string;
  /** Parameter names, in display order; all are in pixels. */
  paramNames: string[];
  /** Sensible parameter values for a frame of the given size (used to pre-fill the upload form). */
  defaultParams(width: number, height: number): CameraModelParams;
  create(params: CameraModelParams, width: number, height: number): CameraModel;
}

const registry = new Map<string, CameraModelDef>();

export function registerCameraModel(def: CameraModelDef): void {
  registry.set(def.type, def);
}
export function getCameraModelDef(type: string): CameraModelDef | undefined {
  return registry.get(type);
}
export function createCameraModel(
  type: string,
  params: CameraModelParams | null | undefined,
  width: number,
  height: number,
): CameraModel | null {
  const def = registry.get(type);
  if (!def || !(width > 0) || !(height > 0)) return null;
  return def.create(params ?? {}, width, height);
}

registerCameraModel({
  type: 'equirect_360',
  label: '360° equirectangular',
  paramNames: [],
  defaultParams: () => ({}),
  create: (_params, width, height) => ({
    type: 'equirect_360',
    width,
    height,
    project(bearing) {
      const b = normalize(bearing);
      if (b[0] === 0 && b[1] === 0 && b[2] === 0) return null;
      const lon = Math.atan2(b[0], b[2]);
      const lat = Math.asin(Math.max(-1, Math.min(1, -b[1])));
      return [(lon / (2 * Math.PI) + 0.5) * width, (0.5 - lat / Math.PI) * height];
    },
    unproject([u, v]) {
      const lon = (u / width - 0.5) * 2 * Math.PI;
      const lat = (0.5 - v / height) * Math.PI;
      return [Math.cos(lat) * Math.sin(lon), -Math.sin(lat), Math.cos(lat) * Math.cos(lon)];
    },
  }),
});

registerCameraModel({
  type: 'pinhole',
  label: 'Pinhole',
  paramNames: ['cx', 'cy', 'f'],
  defaultParams: (width, height) => ({ cx: width / 2, cy: height / 2, f: Math.max(width, height) * 0.8 }),
  create: (params, width, height) => {
    const cx = params.cx ?? width / 2;
    const cy = params.cy ?? height / 2;
    const f = params.f ?? Math.max(width, height) * 0.8;
    return {
      type: 'pinhole',
      width,
      height,
      project(bearing) {
        if (!(bearing[2] > 0)) return null;
        return [(f * bearing[0]) / bearing[2] + cx, (f * bearing[1]) / bearing[2] + cy];
      },
      unproject([u, v]) {
        return normalize([(u - cx) / f, (v - cy) / f, 1]);
      },
    };
  },
});

/**
 * Project a 3D polyline given in camera coordinates. The result is split wherever a point is not
 * visible or the image wraps around (the equirect seam), so every piece can be stroked as is.
 */
export function projectPolyline(pointsCamera: Vec3[], model: CameraModel): Pixel[][] {
  const pieces: Pixel[][] = [];
  let current: Pixel[] = [];
  const flush = () => {
    if (current.length >= 2) pieces.push(current);
    current = [];
  };
  for (const p of pointsCamera) {
    const px = model.project(p);
    if (!px || !Number.isFinite(px[0]) || !Number.isFinite(px[1])) {
      flush();
      continue;
    }
    const prev = current[current.length - 1];
    if (prev && (Math.abs(px[0] - prev[0]) > model.width / 2 || Math.abs(px[1] - prev[1]) > model.height / 2)) flush();
    current.push(px);
  }
  flush();
  return pieces;
}
