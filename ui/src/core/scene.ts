// Pure function: solution (core state) -> description of the 3D scene. The three.js layer only
// draws this description; everything here is unit tested without WebGL.
import type { VideoSolution } from './api-types';
import type { AnnotationToolDef, FeatureShape } from './annotation-tools';
import { hexToRgb, trailColor } from './colors';
import { poseApply, type Quat, type Vec3 } from './math';

export interface ScenePoses {
  count: number;
  /** xyz per pose, world frame (Z up). */
  positions: Float32Array;
  /** rgb per pose, 0..1, by trail. */
  colors: Float32Array;
  /** Frame index of each pose (parallel to positions). */
  frameIndices: Int32Array;
}

export interface SceneTrailPath {
  trailId: string | null;
  color: string;
  /** Range in ScenePoses (consecutive frames of one trail). */
  start: number;
  count: number;
}

export interface SceneObject {
  objectId: string;
  position: Vec3;
  /** R_world_object as [w, x, y, z]. */
  quaternion: Quat;
}

export interface SceneFeature {
  featureId: string;
  objectId: string;
  type: string;
  /** Shape in world coordinates. */
  shape: FeatureShape;
}

export interface SceneDescription {
  /** Changes when the coordinate frame changes (other video / new solve): the view should refit. */
  key: string;
  /** False while only trail-local initial poses exist (each trail in its own arbitrary frame). */
  solved: boolean;
  poses: ScenePoses;
  trailPaths: SceneTrailPath[];
  objects: SceneObject[];
  features: SceneFeature[];
  bounds: { center: Vec3; radius: number };
}

export const EMPTY_SCENE: SceneDescription = {
  key: 'empty',
  solved: false,
  poses: { count: 0, positions: new Float32Array(0), colors: new Float32Array(0), frameIndices: new Int32Array(0) },
  trailPaths: [],
  objects: [],
  features: [],
  bounds: { center: [0, 0, 0], radius: 5 },
};

function transformShape(shape: FeatureShape, apply: (p: Vec3) => Vec3): FeatureShape {
  switch (shape.kind) {
    case 'point':
      return { kind: 'point', position: apply(shape.position) };
    case 'segment':
      return { kind: 'segment', a: apply(shape.a), b: apply(shape.b) };
    case 'cylinder':
      return { kind: 'cylinder', a: apply(shape.a), b: apply(shape.b), radius: shape.radius };
  }
}

export interface BuildSceneInput {
  solution: VideoSolution | null;
  /** Trail ids in display order (colour = position in this list); unknown trails are appended. */
  trailOrder?: readonly string[];
  tools?: ReadonlyMap<string, AnnotationToolDef>;
}

export function buildScene({ solution, trailOrder = [], tools = new Map() }: BuildSceneInput): SceneDescription {
  if (!solution) return EMPTY_SCENE;
  const frames = [...solution.frames].sort((a, b) => a.index - b.index);
  const n = frames.length;
  const positions = new Float32Array(n * 3);
  const colors = new Float32Array(n * 3);
  const frameIndices = new Int32Array(n);

  const ordinals = new Map<string, number>();
  trailOrder.forEach((id, i) => ordinals.set(id, i));
  const ordinalOf = (trailId: string | null): number => {
    if (trailId == null) return -1;
    let ordinal = ordinals.get(trailId);
    if (ordinal === undefined) {
      ordinal = ordinals.size;
      ordinals.set(trailId, ordinal);
    }
    return ordinal;
  };

  const trailPaths: SceneTrailPath[] = [];
  let min: Vec3 = [Infinity, Infinity, Infinity];
  let max: Vec3 = [-Infinity, -Infinity, -Infinity];
  const grow = (p: Vec3) => {
    min = [Math.min(min[0], p[0]), Math.min(min[1], p[1]), Math.min(min[2], p[2])];
    max = [Math.max(max[0], p[0]), Math.max(max[1], p[1]), Math.max(max[2], p[2])];
  };

  let path: SceneTrailPath | null = null;
  let previousIndex = Number.NaN;
  frames.forEach((frame, i) => {
    const t = frame.T_world_frame.t;
    positions.set(t, i * 3);
    const color = trailColor(ordinalOf(frame.trail_id));
    colors.set(hexToRgb(color), i * 3);
    frameIndices[i] = frame.index;
    grow(t);
    if (!path || path.trailId !== frame.trail_id || frame.index !== previousIndex + 1) {
      path = { trailId: frame.trail_id, color, start: i, count: 0 };
      trailPaths.push(path);
    }
    path.count += 1;
    previousIndex = frame.index;
  });

  const objects: SceneObject[] = solution.objects.map((o) => {
    grow(o.T_world_object.t);
    return { objectId: o.object_id, position: o.T_world_object.t, quaternion: o.T_world_object.q };
  });
  const objectPoses = new Map(solution.objects.map((o) => [o.object_id, o.T_world_object]));
  const features: SceneFeature[] = [];
  for (const feature of solution.features) {
    const pose = objectPoses.get(feature.object_id);
    const local = feature.geometry ? tools.get(feature.annotation_type)?.sceneShape?.(feature.geometry) : null;
    if (!pose || !local) continue;
    features.push({
      featureId: feature.feature_id,
      objectId: feature.object_id,
      type: feature.annotation_type,
      shape: transformShape(local, (p) => poseApply(pose, p)),
    });
  }

  const empty = !Number.isFinite(min[0]);
  const center: Vec3 = empty ? [0, 0, 0] : [(min[0] + max[0]) / 2, (min[1] + max[1]) / 2, (min[2] + max[2]) / 2];
  const radius = empty ? 5 : Math.max(1, Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]) / 2);

  return {
    key: `${solution.file_id}|${solution.solve_id ?? 'init'}|${solution.revision ?? ''}`,
    solved: solution.solve_id != null,
    poses: { count: n, positions, colors, frameIndices },
    trailPaths,
    objects,
    features,
    bounds: { center, radius },
  };
}

export interface SelectedPose {
  frameIndex: number;
  position: Vec3;
  /** R_world_camera as [w, x, y, z] (camera x right, y down, z forward). */
  quaternion: Quat;
}

/** The pose at which the axis helper is drawn; null when the selected frame has no pose. */
export function selectedPose(solution: VideoSolution | null, frameIndex: number): SelectedPose | null {
  const frame = solution?.frames.find((f) => f.index === frameIndex);
  return frame ? { frameIndex, position: frame.T_world_frame.t, quaternion: frame.T_world_frame.q } : null;
}

/** Screen position of a world point for a column-major view-projection matrix; null when behind the camera. */
export function projectToScreen(
  p: ArrayLike<number>,
  offset: number,
  m: ArrayLike<number>,
  width: number,
  height: number,
): { x: number; y: number; depth: number } | null {
  const x = p[offset] ?? 0;
  const y = p[offset + 1] ?? 0;
  const z = p[offset + 2] ?? 0;
  const w = (m[3] ?? 0) * x + (m[7] ?? 0) * y + (m[11] ?? 0) * z + (m[15] ?? 1);
  if (!(w > 1e-9)) return null;
  const cx = ((m[0] ?? 0) * x + (m[4] ?? 0) * y + (m[8] ?? 0) * z + (m[12] ?? 0)) / w;
  const cy = ((m[1] ?? 0) * x + (m[5] ?? 0) * y + (m[9] ?? 0) * z + (m[13] ?? 0)) / w;
  const cz = ((m[2] ?? 0) * x + (m[6] ?? 0) * y + (m[10] ?? 0) * z + (m[14] ?? 0)) / w;
  return { x: (cx * 0.5 + 0.5) * width, y: (1 - (cy * 0.5 + 0.5)) * height, depth: cz };
}

/**
 * Frame index of the pose dot nearest to a click, or null when none is within `tolerancePx`.
 * `viewProjection` is the column-major 4×4 matrix (projection · view).
 */
export function pickPose(
  poses: ScenePoses,
  viewProjection: ArrayLike<number>,
  width: number,
  height: number,
  x: number,
  y: number,
  tolerancePx = 8,
): number | null {
  let best = -1;
  let bestDistance = Infinity;
  for (let i = 0; i < poses.count; i++) {
    const s = projectToScreen(poses.positions, i * 3, viewProjection, width, height);
    if (!s || s.depth < -1 || s.depth > 1) continue;
    const d = Math.hypot(s.x - x, s.y - y);
    if (d <= tolerancePx && d < bestDistance) {
      best = i;
      bestDistance = d;
    }
  }
  return best >= 0 ? (poses.frameIndices[best] ?? null) : null;
}
