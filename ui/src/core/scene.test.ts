import { describe, expect, it } from 'vitest';
import { resolveAnnotationTools } from './annotation-tools';
import type { VideoSolution } from './api-types';
import { hexToRgb, trailColor } from './colors';
import { quatFromAxisAngle } from './math';
import { buildScene, EMPTY_SCENE, pickPose, projectToScreen, selectedPose } from './scene';
import { toolMap } from './selectors';

const tools = toolMap(
  resolveAnnotationTools({
    annotation_types: [
      { type: 'point_feature', pixel_count: 1, geometry_fields: ['offset'] },
      { type: 'edge_line', pixel_count: 2, geometry_fields: ['point', 'direction'] },
      { type: 'cylinder_silhouette', pixel_count: 2, geometry_fields: ['origin', 'axis', 'radius'] },
    ],
  }),
);

const q90 = quatFromAxisAngle([0, 0, 1], Math.PI / 2);

function solution(overrides: Partial<VideoSolution> = {}): VideoSolution {
  return {
    file_id: 'v',
    solve_id: 's1',
    revision: 3,
    stale: false,
    // deliberately unordered, with a gap between 2 and 5
    frames: [
      { frame_id: 'v:5', index: 5, trail_id: 'b', T_world_frame: { t: [5, 0, 1], q: [1, 0, 0, 0] } },
      { frame_id: 'v:0', index: 0, trail_id: 'a', T_world_frame: { t: [0, 0, 1], q: [1, 0, 0, 0] } },
      { frame_id: 'v:1', index: 1, trail_id: 'a', T_world_frame: { t: [1, 0, 1], q: q90 } },
      { frame_id: 'v:2', index: 2, trail_id: 'a', T_world_frame: { t: [2, 0, 1], q: [1, 0, 0, 0] } },
      { frame_id: 'v:6', index: 6, trail_id: 'b', T_world_frame: { t: [6, 4, 1], q: [1, 0, 0, 0] } },
    ],
    trails: [],
    objects: [{ object_id: 'o', T_world_object: { t: [10, 0, 0], q: q90 } }],
    features: [
      { feature_id: 'p', object_id: 'o', annotation_type: 'point_feature', geometry: { offset: [1, 0, 0] } },
      { feature_id: 'l', object_id: 'o', annotation_type: 'edge_line', geometry: { point: [0, 0, 0], direction: [0, 0, 1] } },
      { feature_id: 'c', object_id: 'o', annotation_type: 'cylinder_silhouette', geometry: { origin: [0, 0, 0], axis: [1, 0, 0], radius: 0.3 } },
      { feature_id: 'orphan', object_id: 'missing', annotation_type: 'point_feature', geometry: { offset: [0, 0, 0] } },
      { feature_id: 'unknown', object_id: 'o', annotation_type: 'mystery', geometry: { offset: [0, 0, 0] } },
    ],
    residuals: [],
    gauge_notes: [],
    ...overrides,
  };
}

describe('buildScene', () => {
  it('is empty without a solution', () => {
    expect(buildScene({ solution: null })).toBe(EMPTY_SCENE);
  });

  it('has one position, colour and frame index per pose, ordered by frame', () => {
    const scene = buildScene({ solution: solution(), trailOrder: ['a', 'b'], tools });
    expect(scene.poses.count).toBe(5);
    expect(Array.from(scene.poses.frameIndices)).toEqual([0, 1, 2, 5, 6]);
    expect(Array.from(scene.poses.positions.slice(0, 6))).toEqual([0, 0, 1, 1, 0, 1]);
    const a = hexToRgb(trailColor(0));
    const b = hexToRgb(trailColor(1));
    expect(Array.from(scene.poses.colors.slice(0, 3))).toEqual(Array.from(new Float32Array(a)));
    expect(Array.from(scene.poses.colors.slice(9, 12))).toEqual(Array.from(new Float32Array(b)));
  });

  it('colours by the given trail order, appending unknown trails', () => {
    const scene = buildScene({ solution: solution(), trailOrder: ['b'], tools });
    expect(scene.trailPaths.map((p) => [p.trailId, p.color])).toEqual([['a', trailColor(1)], ['b', trailColor(0)]]);
  });

  it('splits paths at trail changes and at gaps in the frame indices', () => {
    const gap = solution();
    gap.frames.push({ frame_id: 'v:9', index: 9, trail_id: 'b', T_world_frame: { t: [9, 0, 1], q: [1, 0, 0, 0] } });
    const scene = buildScene({ solution: gap, trailOrder: ['a', 'b'], tools });
    expect(scene.trailPaths.map((p) => [p.trailId, p.start, p.count])).toEqual([['a', 0, 3], ['b', 3, 2], ['b', 5, 1]]);
  });

  it('places objects and features in the world', () => {
    const scene = buildScene({ solution: solution(), tools });
    expect(scene.objects).toEqual([{ objectId: 'o', position: [10, 0, 0], quaternion: q90 }]);
    expect(scene.features.map((f) => f.featureId)).toEqual(['p', 'l', 'c']); // orphan and unknown type are skipped
    const point = scene.features[0]!.shape;
    expect(point.kind).toBe('point');
    if (point.kind === 'point') {
      // offset (1,0,0) rotated 90° about z, then translated
      expect(point.position[0]).toBeCloseTo(10);
      expect(point.position[1]).toBeCloseTo(1);
    }
    const cylinder = scene.features[2]!.shape;
    if (cylinder.kind === 'cylinder') {
      expect(cylinder.a[1]).toBeCloseTo(-1.5);
      expect(cylinder.b[1]).toBeCloseTo(1.5);
      expect(cylinder.radius).toBe(0.3);
    } else throw new Error('expected a cylinder');
  });

  it('reports bounds over poses and objects', () => {
    const scene = buildScene({ solution: solution(), tools });
    expect(scene.bounds.center).toEqual([5, 2, 0.5]);
    expect(scene.bounds.radius).toBeCloseTo(Math.hypot(10, 4, 1) / 2);
    expect(buildScene({ solution: solution({ frames: [], objects: [], features: [] }) }).bounds).toEqual({ center: [0, 0, 0], radius: 5 });
  });

  it('flags trail-local scenes and changes its key with the coordinate frame', () => {
    const solved = buildScene({ solution: solution() });
    const initial = buildScene({ solution: solution({ solve_id: null, revision: null }) });
    expect(solved.solved).toBe(true);
    expect(initial.solved).toBe(false);
    expect(initial.key).not.toBe(solved.key);
    expect(buildScene({ solution: solution() }).key).toBe(solved.key);
  });

  it('handles many thousands of frames', () => {
    const frames = Array.from({ length: 50_000 }, (_, index) => ({ frame_id: `v:${index}`, index, trail_id: index < 30_000 ? 'a' : 'b', T_world_frame: { t: [index, 0, 0] as [number, number, number], q: [1, 0, 0, 0] as [number, number, number, number] } }));
    const scene = buildScene({ solution: solution({ frames, objects: [], features: [] }) });
    expect(scene.poses.count).toBe(50_000);
    expect(scene.trailPaths.map((p) => p.count)).toEqual([30_000, 20_000]);
  });
});

describe('selectedPose', () => {
  it('is the pose of the selected frame (position + orientation for the axis helper)', () => {
    expect(selectedPose(solution(), 1)).toEqual({ frameIndex: 1, position: [1, 0, 1], quaternion: q90 });
  });
  it('is null when the frame has no pose', () => {
    expect(selectedPose(solution(), 3)).toBeNull();
    expect(selectedPose(null, 0)).toBeNull();
  });
});

describe('picking', () => {
  // Orthographic-like matrix: x,y in [-10,10] map to the 200×200 viewport, depth = z/100.
  const m = [0.1, 0, 0, 0, 0, 0.1, 0, 0, 0, 0, 0.01, 0, 0, 0, 0, 1];
  const scene = buildScene({ solution: solution() });

  it('projects to screen coordinates (y down)', () => {
    expect(projectToScreen([5, 5, 0], 0, m, 200, 200)).toEqual({ x: 150, y: 50, depth: 0 });
    expect(projectToScreen([0, 0, 0], 0, [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, -1, 0, 0, 0, 0], 100, 100)).toBeNull(); // w = 0
  });

  it('returns the frame index of the nearest dot within the tolerance', () => {
    // frame 5 is at world (5,0,1) → screen (150, 100)
    expect(pickPose(scene.poses, m, 200, 200, 151, 101, 8)).toBe(5);
    // between frames 0 (100,100) and 1 (110,100): nearest wins
    expect(pickPose(scene.poses, m, 200, 200, 104, 100, 8)).toBe(0);
    expect(pickPose(scene.poses, m, 200, 200, 106, 100, 8)).toBe(1);
  });

  it('returns null when nothing is near', () => {
    expect(pickPose(scene.poses, m, 200, 200, 20, 20, 8)).toBeNull();
    expect(pickPose(EMPTY_SCENE.poses, m, 200, 200, 100, 100)).toBeNull();
  });
});
