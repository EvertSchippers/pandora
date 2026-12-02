// Annotation tool definitions. One definition per annotation type describes everything the core
// needs: how many clicks, the geometry form, how the feature reprojects into a frame and how it is
// drawn in the 3D scene. Adding a type = one registerAnnotationTool call here (+ optionally an
// overlay renderer in ui/overlays.ts). Types that the server announces in GET /capabilities but that
// have no definition get a generic one (clicks + geometry fields), so they are usable right away.
import type { AnnotationTypeCapability, Capabilities, Geometry, Pixel } from './api-types';
import { projectPolyline, type CameraModel } from './camera-models';
import { add, cross, dot, norm, normalize, scale, sub, type Vec3 } from './math';
import { parseNumber } from './units';

export interface GeometryFieldDef {
  name: string;
  kind: 'vec3' | 'scalar';
  label: string;
  /** Display unit; values are metres in the UI and on the wire. */
  unit: string;
  default: number | Vec3;
  /** Vector must not be zero (directions, axes). */
  nonZero?: boolean;
  /** Scalar must be > 0. */
  positive?: boolean;
}

export interface ReprojectContext {
  model: CameraModel;
  /** Point in the object frame -> camera frame. */
  toCamera(pObject: Vec3): Vec3;
  /** Camera centre expressed in the object frame. */
  cameraInObject: Vec3;
}

export type FeatureShape =
  | { kind: 'point'; position: Vec3 }
  | { kind: 'segment'; a: Vec3; b: Vec3 }
  | { kind: 'cylinder'; a: Vec3; b: Vec3; radius: number };

export interface AnnotationToolDef {
  type: string;
  label: string;
  description: string;
  /** Number of clicks (pixels) of one sighting. */
  pixelCount: number;
  /** One hint per click, shown in the status bar while drawing. */
  clickHints: string[];
  geometryFields: GeometryFieldDef[];
  /** Predicted image of the feature as pixel polylines (a single-point polyline for a point). */
  reproject?(geometry: Geometry, ctx: ReprojectContext): Pixel[][];
  /** Shape in the object frame for the 3D view. */
  sceneShape?(geometry: Geometry): FeatureShape | null;
}

const registry = new Map<string, AnnotationToolDef>();

export function registerAnnotationTool(def: AnnotationToolDef): void {
  registry.set(def.type, def);
}
export function getRegisteredAnnotationTool(type: string): AnnotationToolDef | undefined {
  return registry.get(type);
}

function vec3Of(value: unknown): Vec3 | null {
  if (!Array.isArray(value) || value.length !== 3) return null;
  const [x, y, z] = value as unknown[];
  if (typeof x !== 'number' || typeof y !== 'number' || typeof z !== 'number') return null;
  return Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z) ? [x, y, z] : null;
}
const numberOf = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);

/** Sample the infinite line p + t·d evenly in viewing angle as seen from `eye` (all in one frame). */
export function sampleLineByViewAngle(p: Vec3, direction: Vec3, eye: Vec3, stepDeg = 2, maxDeg = 86): Vec3[] {
  const d = normalize(direction);
  if (norm(d) === 0) return [];
  const t0 = dot(sub(eye, p), d);
  const foot = add(p, scale(d, t0));
  const dist = Math.max(norm(sub(eye, foot)), 1e-6);
  const points: Vec3[] = [];
  for (let a = -maxDeg; a <= maxDeg + 1e-9; a += stepDeg) {
    points.push(add(foot, scale(d, dist * Math.tan((a * Math.PI) / 180))));
  }
  return points;
}

registerAnnotationTool({
  type: 'point_feature',
  label: 'Point',
  description: 'A point on an object (1 click)',
  pixelCount: 1,
  clickHints: ['Click the point'],
  geometryFields: [{ name: 'offset', kind: 'vec3', label: 'Offset in object', unit: 'm', default: [0, 0, 0] }],
  reproject(geometry, ctx) {
    const offset = vec3Of(geometry.offset);
    if (!offset) return [];
    const px = ctx.model.project(ctx.toCamera(offset));
    return px ? [[px]] : [];
  },
  sceneShape(geometry) {
    const offset = vec3Of(geometry.offset);
    return offset ? { kind: 'point', position: offset } : null;
  },
});

registerAnnotationTool({
  type: 'edge_line',
  label: 'Edge line',
  description: 'A straight edge of an object (2 clicks: start and stop on the edge)',
  pixelCount: 2,
  clickHints: ['Click the start of the edge', 'Click the end of the edge'],
  geometryFields: [
    { name: 'point', kind: 'vec3', label: 'Point on line', unit: 'm', default: [0, 0, 0] },
    { name: 'direction', kind: 'vec3', label: 'Direction', unit: '', default: [0, 0, 1], nonZero: true },
  ],
  reproject(geometry, ctx) {
    const point = vec3Of(geometry.point);
    const direction = vec3Of(geometry.direction);
    if (!point || !direction) return [];
    return projectPolyline(sampleLineByViewAngle(point, direction, ctx.cameraInObject).map(ctx.toCamera), ctx.model);
  },
  sceneShape(geometry) {
    const point = vec3Of(geometry.point);
    const direction = vec3Of(geometry.direction);
    if (!point || !direction || norm(direction) === 0) return null;
    const d = scale(normalize(direction), 1.5);
    return { kind: 'segment', a: sub(point, d), b: add(point, d) };
  },
});

registerAnnotationTool({
  type: 'cylinder_silhouette',
  label: 'Cylinder',
  description: 'The silhouette of a cylinder such as a pole (2 clicks along one side)',
  pixelCount: 2,
  clickHints: ['Click a point on the silhouette', 'Click a second point on the same silhouette'],
  geometryFields: [
    { name: 'origin', kind: 'vec3', label: 'Axis origin', unit: 'm', default: [0, 0, 0] },
    { name: 'axis', kind: 'vec3', label: 'Axis direction', unit: '', default: [0, 0, 1], nonZero: true },
    { name: 'radius', kind: 'scalar', label: 'Radius', unit: 'm', default: 0.1, positive: true },
  ],
  reproject(geometry, ctx) {
    const origin = vec3Of(geometry.origin);
    const axisRaw = vec3Of(geometry.axis);
    const radius = numberOf(geometry.radius);
    if (!origin || !axisRaw || radius == null || norm(axisRaw) === 0) return [];
    const axis = normalize(axisRaw);
    const rel = sub(ctx.cameraInObject, origin);
    const w = sub(rel, scale(axis, dot(rel, axis)));
    const dist = norm(w);
    if (dist <= radius) return []; // camera inside the cylinder
    const e1 = scale(w, 1 / dist);
    const e2 = cross(axis, e1);
    const alpha = Math.acos(radius / dist);
    const lines: Pixel[][] = [];
    for (const sign of [1, -1]) {
      const tangent = add(origin, add(scale(e1, radius * Math.cos(alpha)), scale(e2, sign * radius * Math.sin(alpha))));
      lines.push(...projectPolyline(sampleLineByViewAngle(tangent, axis, ctx.cameraInObject).map(ctx.toCamera), ctx.model));
    }
    return lines;
  },
  sceneShape(geometry) {
    const origin = vec3Of(geometry.origin);
    const axis = vec3Of(geometry.axis);
    const radius = numberOf(geometry.radius);
    if (!origin || !axis || radius == null || norm(axis) === 0) return null;
    const d = scale(normalize(axis), 1.5);
    return { kind: 'cylinder', a: sub(origin, d), b: add(origin, d), radius };
  },
});

const SCALAR_FIELD_NAMES = new Set(['radius', 'length', 'width', 'height', 'diameter', 'distance', 'size']);
const titleCase = (name: string) => name.replace(/[_-]+/g, ' ').replace(/^\w/, (c) => c.toUpperCase());

/** A usable definition for a type that only the server knows about. */
export function genericToolFromCapability(cap: AnnotationTypeCapability): AnnotationToolDef {
  const pixelCount = Math.max(1, Math.floor(cap.pixel_count || 1));
  return {
    type: cap.type,
    label: titleCase(cap.type),
    description: `${titleCase(cap.type)} (${pixelCount} click${pixelCount === 1 ? '' : 's'})`,
    pixelCount,
    clickHints: Array.from({ length: pixelCount }, (_, i) => `Click point ${i + 1} of ${pixelCount}`),
    geometryFields: (cap.geometry_fields ?? []).map((name) =>
      SCALAR_FIELD_NAMES.has(name)
        ? { name, kind: 'scalar' as const, label: titleCase(name), unit: 'm', default: 0.1 }
        : { name, kind: 'vec3' as const, label: titleCase(name), unit: 'm', default: [0, 0, 0] as Vec3 },
    ),
  };
}

/** The tools to offer, in server order: registered definitions where known, generic ones otherwise. */
export function resolveAnnotationTools(capabilities: Pick<Capabilities, 'annotation_types'> | null): AnnotationToolDef[] {
  if (!capabilities) return [];
  return capabilities.annotation_types.map((cap) => registry.get(cap.type) ?? genericToolFromCapability(cap));
}

/** Form state of the geometry inputs: text per component, so half-typed numbers survive. */
export type GeometryFormValues = Record<string, string[]>;

export function defaultGeometryForm(tool: AnnotationToolDef, geometry?: Geometry | null): GeometryFormValues {
  const form: GeometryFormValues = {};
  for (const field of tool.geometryFields) {
    const value = geometry?.[field.name] ?? field.default;
    form[field.name] = (Array.isArray(value) ? value : [value]).map((n) => String(n));
  }
  return form;
}

export type GeometryResult = { ok: true; geometry: Geometry } | { ok: false; errors: Record<string, string> };

/** Validate the geometry form and build the wire geometry (metres). */
export function buildGeometry(tool: AnnotationToolDef, form: GeometryFormValues): GeometryResult {
  const geometry: Geometry = {};
  const errors: Record<string, string> = {};
  for (const field of tool.geometryFields) {
    const count = field.kind === 'vec3' ? 3 : 1;
    const numbers = Array.from({ length: count }, (_, i) => parseNumber(form[field.name]?.[i]));
    if (numbers.some((n) => n == null)) {
      errors[field.name] = 'Enter a number';
      continue;
    }
    const values = numbers as number[];
    if (field.kind === 'vec3') {
      if (field.nonZero && values.every((n) => n === 0)) errors[field.name] = 'Must not be zero';
      else geometry[field.name] = values;
    } else if (field.positive && !((values[0] ?? 0) > 0)) errors[field.name] = 'Must be greater than 0';
    else geometry[field.name] = values[0] ?? 0;
  }
  return Object.keys(errors).length > 0 ? { ok: false, errors } : { ok: true, geometry };
}
