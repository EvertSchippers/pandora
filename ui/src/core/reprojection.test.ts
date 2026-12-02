import { describe, expect, it } from 'vitest';
import { resolveAnnotationTools } from './annotation-tools';
import type { VideoSolution } from './api-types';
import { createCameraModel } from './camera-models';
import { quatFromCameraAngles } from './math';
import { annotationErrorPx, reprojectFeatures } from './reprojection';
import { toolMap } from './selectors';

const tools = toolMap(
  resolveAnnotationTools({
    annotation_types: [
      { type: 'point_feature', pixel_count: 1, geometry_fields: ['offset'] },
      { type: 'edge_line', pixel_count: 2, geometry_fields: ['point', 'direction'] },
    ],
  }),
);
const model = createCameraModel('equirect_360', {}, 3600, 1800)!;

// Camera at (0,0,2) looking along world +X; object 10 m ahead.
const solution: VideoSolution = {
  file_id: 'v', solve_id: 's', revision: 1, stale: false,
  frames: [{ frame_id: 'v:0', index: 0, trail_id: 't', T_world_frame: { t: [0, 0, 2], q: quatFromCameraAngles(0) } }],
  trails: [],
  objects: [{ object_id: 'o', T_world_object: { t: [10, 0, 0], q: [1, 0, 0, 0] } }],
  features: [
    { feature_id: 'top', object_id: 'o', annotation_type: 'point_feature', geometry: { offset: [0, 0, 2] } },
    { feature_id: 'left', object_id: 'o', annotation_type: 'point_feature', geometry: { offset: [0, 10, 2] } },
    { feature_id: 'pole', object_id: 'o', annotation_type: 'edge_line', geometry: { point: [0, 0, 0], direction: [0, 0, 1] } },
    { feature_id: 'lost', object_id: 'gone', annotation_type: 'point_feature', geometry: { offset: [0, 0, 0] } },
  ],
  residuals: [], gauge_notes: [],
};

describe('reprojectFeatures', () => {
  it('projects solved features through object pose, frame pose and camera model', () => {
    const result = reprojectFeatures(solution, 0, model, tools);
    expect(result.map((r) => r.featureId)).toEqual(['top', 'left', 'pole']);
    const top = result[0]!.polylines[0]![0]!;
    expect(top[0]).toBeCloseTo(1800); // straight ahead
    expect(top[1]).toBeCloseTo(900); // at camera height → on the horizon
    const left = result[1]!.polylines[0]![0]!;
    expect(left[0]).toBeCloseTo(1800 - 450); // world +Y is to the left of a camera heading +X: 45°
    expect(left[1]).toBeCloseTo(900);
    for (const p of result[2]!.polylines.flat()) expect(p[0]).toBeCloseTo(1800); // a vertical pole straight ahead
  });

  it('is empty before the first solve, for unposed frames and without a model', () => {
    expect(reprojectFeatures({ ...solution, solve_id: null }, 0, model, tools)).toEqual([]);
    expect(reprojectFeatures(solution, 5, model, tools)).toEqual([]);
    expect(reprojectFeatures(solution, 0, null, tools)).toEqual([]);
    expect(reprojectFeatures(null, 0, model, tools)).toEqual([]);
  });

  it('measures how far an annotation is from the reprojection', () => {
    const [top, , pole] = reprojectFeatures(solution, 0, model, tools);
    expect(annotationErrorPx({ pixels: [[1803, 904]] }, top!.polylines)).toBeCloseTo(5);
    expect(annotationErrorPx({ pixels: [[1800, 950], [1812, 990]] }, pole!.polylines)).toBeCloseTo(12);
  });
});
