// Renders a frame of the synthetic world as an SVG data URL. Pure string work (no canvas), so the
// FakeApi runs unchanged in Node tests and in the browser, at any "resolution".
import { getRegisteredAnnotationTool } from '../../core/annotation-tools';
import type { Pixel } from '../../core/api-types';
import { createCameraModel, projectPolyline, type CameraModel } from '../../core/camera-models';
import { norm, poseApply, poseCompose, poseInverse, type Pose, type Vec3 } from '../../core/math';
import { LAMP_HEIGHT, MARKER_HEIGHT, SHED_SIZE, seededRandom, type FakeObject, type FakeVideoSpec } from './world';

const fmt = (n: number) => (Math.round(n * 10) / 10).toString();
const pathOf = (lines: Pixel[][]) =>
  lines.map((line) => line.map((p, i) => `${i === 0 ? 'M' : 'L'}${fmt(p[0])} ${fmt(p[1])}`).join('')).join('');

function sampleSegment(a: Vec3, b: Vec3, step: number): Vec3[] {
  const length = norm([b[0] - a[0], b[1] - a[1], b[2] - a[2]]);
  const n = Math.max(1, Math.ceil(length / step));
  return Array.from({ length: n + 1 }, (_, i): Vec3 => {
    const s = i / n;
    return [a[0] + (b[0] - a[0]) * s, a[1] + (b[1] - a[1]) * s, a[2] + (b[2] - a[2]) * s];
  });
}

export interface RenderOptions {
  /** Output size in pixels (the picture always covers the whole frame). */
  width: number;
  height: number;
  /** Lower detail for thumbnails keeps the data URLs small. */
  detail: 'thumb' | 'full';
}

export function renderFrameSvg(spec: FakeVideoSpec, objects: readonly FakeObject[], index: number, options: RenderOptions): string {
  const W = spec.width;
  const H = spec.height;
  const model = createCameraModel(spec.cameraModelType, spec.cameraModelParams, W, H) as CameraModel;
  const T_world_frame = spec.pose(index);
  const T_frame_world = poseInverse(T_world_frame);
  const toCam = (p: Vec3) => poseApply(T_frame_world, p);
  const eye = T_world_frame.t;
  const pxPerRad = spec.cameraModelType === 'pinhole' ? (spec.cameraModelParams.f ?? W) : W / (2 * Math.PI);
  const full = options.detail === 'full';
  const lineOf = (a: Vec3, b: Vec3, step: number) => projectPolyline(sampleSegment(a, b, step).map(toCam), model);
  const out: string[] = [];

  // Sky and ground (cameras in the demo are level, so the horizon is a horizontal line).
  const horizon = spec.cameraModelType === 'pinhole' ? (spec.cameraModelParams.cy ?? H / 2) : H / 2;
  out.push(
    '<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#2f5d8f"/><stop offset="1" stop-color="#b9d3e6"/></linearGradient>' +
      '<linearGradient id="gnd" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#8a9a72"/><stop offset="1" stop-color="#4f5f3f"/></linearGradient></defs>',
    `<rect width="${W}" height="${fmt(horizon)}" fill="url(#sky)"/>`,
    `<rect y="${fmt(horizon)}" width="${W}" height="${fmt(H - horizon)}" fill="url(#gnd)"/>`,
  );

  // Ground grid, 2 m pitch.
  const extent = 18;
  const step = full ? 0.5 : 2;
  const grid: Pixel[][] = [];
  for (let c = -extent; c <= extent; c += 2) {
    grid.push(...lineOf([c, -extent, 0], [c, extent, 0], step), ...lineOf([-extent, c, 0], [extent, c, 0], step));
  }
  out.push(`<path d="${pathOf(grid)}" fill="none" stroke="#f4f7ec" stroke-opacity="0.35" stroke-width="${full ? 3 : 8}"/>`);

  // Pebbles: texture to zoom in on.
  if (full) {
    const random = seededRandom(7);
    const pebbles: string[] = [];
    for (let i = 0; i < 160; i++) {
      const p: Vec3 = [(random() - 0.5) * 30, (random() - 0.5) * 30, 0];
      const shade = 40 + Math.floor(random() * 50);
      const camera = toCam(p);
      const px = model.project(camera);
      const r = Math.min(40, (0.07 * pxPerRad) / Math.max(0.5, norm(camera)));
      if (px && r > 0.6) pebbles.push(`<circle cx="${fmt(px[0])}" cy="${fmt(px[1])}" r="${fmt(r)}" fill="rgb(${shade},${shade},${shade - 10})"/>`);
    }
    out.push(pebbles.join(''));
  }

  // Compass letters on the horizon.
  const compass: [string, Vec3][] = [['E', [1, 0, 0]], ['N', [0, 1, 0]], ['W', [-1, 0, 0]], ['S', [0, -1, 0]]];
  for (const [letter, direction] of compass) {
    const px = model.project(poseApply({ t: [0, 0, 0], q: T_frame_world.q }, direction));
    if (px) {
      out.push(
        `<text x="${fmt(px[0])}" y="${fmt(px[1] - H * 0.02)}" font-family="sans-serif" font-size="${fmt(H / 16)}" font-weight="700" text-anchor="middle" fill="#ffffff" fill-opacity="0.7">${letter}</text>`,
      );
    }
  }

  const strokeFor = (worldPoint: Vec3, size: number, min = 2) =>
    fmt(Math.max(min, (size * pxPerRad) / Math.max(0.3, norm([worldPoint[0] - eye[0], worldPoint[1] - eye[1], worldPoint[2] - eye[2]]))));
  const dot = (world: Vec3, size: number, fill: string, stroke = 'none') => {
    const px = model.project(toCam(world));
    if (px) out.push(`<circle cx="${fmt(px[0])}" cy="${fmt(px[1])}" r="${strokeFor(world, size / 2)}" fill="${fill}" stroke="${stroke}" stroke-width="${full ? 2 : 6}"/>`);
  };

  for (const object of objects) {
    const T = object.T_world_object;
    const world = (p: Vec3) => poseApply(T, p);
    if (object.object_id === 'shed') {
      const [sx, sy, sz] = SHED_SIZE;
      const corner = (i: number): Vec3 => world([i & 1 ? sx : 0, i & 2 ? sy : 0, i & 4 ? sz : 0]);
      const edges: Pixel[][] = [];
      for (let i = 0; i < 8; i++) {
        for (const bit of [1, 2, 4]) if (!(i & bit)) edges.push(...lineOf(corner(i), corner(i | bit), full ? 0.2 : 0.8));
      }
      out.push(`<path d="${pathOf(edges)}" fill="none" stroke="#6b3f1d" stroke-width="${strokeFor(world([sx / 2, sy / 2, sz / 2]), 0.08, full ? 3 : 10)}" stroke-linecap="round"/>`);
      dot(world([1.5, 0, 0]), 0.16, '#ffd23f', '#3a2a00');
    } else if (object.object_id === 'lamp-post') {
      const shaft = lineOf(world([0, 0, 0]), world([0, 0, LAMP_HEIGHT]), full ? 0.15 : 0.6);
      out.push(`<path d="${pathOf(shaft)}" fill="none" stroke="#39424e" stroke-width="${strokeFor(world([0, 0, 1.6]), 0.3, full ? 3 : 10)}"/>`);
      dot(world([0, 0, LAMP_HEIGHT]), 0.5, '#ffe9a8', '#39424e');
    } else if (object.object_id === 'survey-marker') {
      const pole = lineOf(world([0, 0, 0]), world([0, 0, MARKER_HEIGHT]), full ? 0.1 : 0.4);
      out.push(`<path d="${pathOf(pole)}" fill="none" stroke="#f2f2f2" stroke-width="${strokeFor(world([0, 0, 0.6]), 0.04, full ? 2 : 8)}"/>`);
      dot(world([0, 0, 0]), 0.3, '#ffffff', '#111111');
      dot(world([0, 0, 0]), 0.1, '#111111');
      dot(world([0, 0, MARKER_HEIGHT]), 0.2, '#e63946', '#ffffff');
    }
  }

  out.push(
    `<text x="${fmt(W * 0.012)}" y="${fmt(H * 0.05)}" font-family="monospace" font-size="${fmt(H / 30)}" fill="#ffffff" fill-opacity="0.85">${spec.fileId} · frame ${index}</text>`,
  );

  return `<svg xmlns="http://www.w3.org/2000/svg" width="${options.width}" height="${options.height}" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${out.join('')}</svg>`;
}

export const svgDataUrl = (svg: string): string => `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;

/** Ground-truth image of a feature: where an accurate annotation would be clicked. */
export function truthPolylines(
  spec: FakeVideoSpec,
  index: number,
  T_world_object: Pose,
  annotationType: string,
  geometry: Record<string, number | number[]>,
): Pixel[][] {
  const tool = getRegisteredAnnotationTool(annotationType);
  const model = createCameraModel(spec.cameraModelType, spec.cameraModelParams, spec.width, spec.height);
  if (!tool?.reproject || !model) return [];
  const T_frame_object = poseCompose(poseInverse(spec.pose(index)), T_world_object);
  return tool.reproject(geometry, {
    model,
    toCamera: (p) => poseApply(T_frame_object, p),
    cameraInObject: poseInverse(T_frame_object).t,
  });
}
