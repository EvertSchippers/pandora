// The synthetic world behind the demo mode: a ground plane with a few objects and cameras moving
// through it. Ground truth is known, so the fake solve can report honest residuals.
import type { CameraModelParams, Feature, Geometry } from '../../core/api-types';
import { quatFromAxisAngle, quatFromCameraAngles, type Pose, type Vec3 } from '../../core/math';

export interface FakeObject {
  object_id: string;
  T_world_object: Pose;
  features: Feature[];
}

const feature = (object_id: string, feature_id: string, annotation_type: string, geometry: Geometry): Feature => ({
  feature_id,
  object_id,
  annotation_type,
  geometry,
  free: false,
});

export const SHED_SIZE: Vec3 = [3, 2, 2.4];
export const LAMP_HEIGHT = 4.5;
export const MARKER_HEIGHT = 1.2;

export function demoObjects(): FakeObject[] {
  return [
    {
      object_id: 'survey-marker',
      T_world_object: { t: [1, 4, 0], q: [1, 0, 0, 0] },
      features: [
        feature('survey-marker', 'sm-base', 'point_feature', { offset: [0, 0, 0] }),
        feature('survey-marker', 'sm-top', 'point_feature', { offset: [0, 0, MARKER_HEIGHT] }),
      ],
    },
    {
      object_id: 'lamp-post',
      T_world_object: { t: [3, -4, 0], q: [1, 0, 0, 0] },
      features: [feature('lamp-post', 'lp-shaft', 'cylinder_silhouette', { origin: [0, 0, 0], axis: [0, 0, 1], radius: 0.15 })],
    },
    {
      object_id: 'shed',
      T_world_object: { t: [-5, 5, 0], q: quatFromAxisAngle([0, 0, 1], 0.35) },
      features: [
        feature('shed', 'shed-corner', 'edge_line', { point: [0, 0, 0], direction: [0, 0, 1] }),
        feature('shed', 'shed-eave', 'edge_line', { point: [0, 0, SHED_SIZE[2]], direction: [1, 0, 0] }),
        feature('shed', 'shed-door', 'point_feature', { offset: [1.5, 0, 0] }),
      ],
    },
  ];
}

export interface FakeVideoSpec {
  fileId: string;
  filename: string;
  cameraModelType: string;
  cameraModelParams: CameraModelParams;
  motionType: string;
  velocity: string;
  width: number;
  height: number;
  fps: number;
  frameCount: number;
  /** First frame index of every trail (starts with 0). */
  trailStarts: number[];
  /** Ground-truth T_world_frame. */
  pose(index: number): Pose;
}

const levelPose = (t: Vec3, yaw: number): Pose => ({ t, q: quatFromCameraAngles(yaw, 0, 0) });

/** 360° walk along an S-curve past the objects. */
export function walkSpec(fileId = 'demo-walk', frameCount = 360): FakeVideoSpec {
  const at = (s: number): Vec3 => [-9 + 18 * s, 2.5 * Math.sin(2 * Math.PI * s), 1.6];
  return {
    fileId,
    filename: `${fileId}.mp4`,
    cameraModelType: 'equirect_360',
    cameraModelParams: {},
    motionType: 'stable_level',
    velocity: 'slow',
    width: 3840,
    height: 1920,
    fps: 30,
    frameCount,
    trailStarts: [0, Math.round(frameCount * 0.6)],
    pose(index) {
      const s = index / Math.max(1, frameCount - 1);
      const a = at(s);
      const b = at(s + 1e-3);
      return levelPose(a, Math.atan2(b[1] - a[1], b[0] - a[0]));
    },
  };
}

/** Pinhole camera circling the scene, looking inwards. Many frames to exercise the 3D view. */
export function orbitSpec(fileId = 'demo-orbit', frameCount = 2400): FakeVideoSpec {
  const width = 1920;
  const height = 1080;
  return {
    fileId,
    filename: `${fileId}.mov`,
    cameraModelType: 'pinhole',
    cameraModelParams: { cx: width / 2, cy: height / 2, f: 900 },
    motionType: 'stable_yaw',
    velocity: 'fast',
    width,
    height,
    fps: 60,
    frameCount,
    trailStarts: [0, Math.round(frameCount * 0.35), Math.round(frameCount * 0.7)],
    pose(index) {
      const angle = (index / frameCount) * 2 * Math.PI * 1.15 - 2.2;
      const radius = 13 + 1.5 * Math.sin(angle * 3);
      const t: Vec3 = [radius * Math.cos(angle), radius * Math.sin(angle), 1.7 + 0.2 * Math.sin(angle * 5)];
      return levelPose(t, Math.atan2(-t[1], -t[0]));
    },
  };
}

function hashString(text: string): number {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return h >>> 0;
}

/** The "video" behind an upload in demo mode: a short pass through the scene, shaped by the id. */
export function uploadSpec(
  fileId: string,
  filename: string,
  cameraModelType: string,
  cameraModelParams: CameraModelParams,
  motionType: string,
  velocity: string,
  frameCount = 150,
): FakeVideoSpec {
  const pinhole = cameraModelType === 'pinhole';
  const width = pinhole ? 1920 : 3840;
  const height = pinhole ? 1080 : 1920;
  const h = hashString(fileId);
  const heading = ((h % 360) * Math.PI) / 180;
  const sway = 1 + ((h >> 9) % 30) / 10;
  const dir: Vec3 = [Math.cos(heading), Math.sin(heading), 0];
  const side: Vec3 = [-dir[1], dir[0], 0];
  const at = (s: number): Vec3 => {
    const along = -8 + 16 * s;
    const across = sway * Math.sin(2 * Math.PI * s);
    return [dir[0] * along + side[0] * across, dir[1] * along + side[1] * across, 1.6];
  };
  return {
    fileId,
    filename,
    cameraModelType,
    cameraModelParams: pinhole ? { cx: width / 2, cy: height / 2, f: 900, ...cameraModelParams } : cameraModelParams,
    motionType,
    velocity,
    width,
    height,
    fps: 30,
    frameCount,
    trailStarts: [0, Math.round(frameCount * 0.5)],
    pose(index) {
      const s = index / Math.max(1, frameCount - 1);
      const a = at(s);
      const b = at(s + 1e-3);
      return levelPose(a, Math.atan2(b[1] - a[1], b[0] - a[0]));
    },
  };
}

/** Deterministic pseudo-random numbers in [0, 1). */
export function seededRandom(seed: number): () => number {
  let state = seed >>> 0 || 1;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 4294967296;
  };
}
