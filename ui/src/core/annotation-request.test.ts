import { describe, expect, it } from 'vitest';
import { buildAnnotationRequest, hitTestAnnotations, type AnnotationDetails } from './annotation-request';
import { defaultGeometryForm, getRegisteredAnnotationTool } from './annotation-tools';
import type { Annotation, ObjectInfo } from './api-types';
import type { AnnotationDraft } from './state';

const point = getRegisteredAnnotationTool('point_feature')!;
const edge = getRegisteredAnnotationTool('edge_line')!;
const draft: AnnotationDraft = { type: 'point_feature', frameId: 'v:3', frameIndex: 3, pixels: [[10.25, 20.5]], stage: 'details' };
const objects: ObjectInfo[] = [
  {
    object_id: 'door',
    features: [
      { feature_id: 'hinge', object_id: 'door', annotation_type: 'point_feature', geometry: { offset: [0, 0, 0] }, free: false },
      { feature_id: 'side', object_id: 'door', annotation_type: 'edge_line', geometry: null, free: true },
    ],
  },
];
const details = (patch: Partial<AnnotationDetails> = {}): AnnotationDetails => ({
  objectId: 'door', newFeature: true, featureId: '', free: true, geometry: defaultGeometryForm(point), sigmaPx: '2', ...patch,
});

describe('buildAnnotationRequest', () => {
  it('new free feature: no feature_id, no geometry, free = true', () => {
    expect(buildAnnotationRequest(draft, point, details({ objectId: ' new-object ' }), objects)).toEqual({
      ok: true,
      objectId: 'new-object',
      body: { annotation_type: 'point_feature', annotation_params: { frame_id: 'v:3', pixels: [[10.25, 20.5]], sigma_px: 2, free: true } },
    });
  });

  it('new feature with known geometry (metres) and a chosen id', () => {
    const result = buildAnnotationRequest(draft, point, details({ free: false, featureId: 'handle', geometry: { offset: ['0.9', '0', '1,05'] }, sigmaPx: '1.5' }), objects);
    expect(result).toEqual({
      ok: true,
      objectId: 'door',
      body: { annotation_type: 'point_feature', annotation_params: { frame_id: 'v:3', pixels: [[10.25, 20.5]], sigma_px: 1.5, feature_id: 'handle', geometry: { offset: [0.9, 0, 1.05] } } },
    });
  });

  it('another sighting of an existing feature only references it', () => {
    const result = buildAnnotationRequest(draft, point, details({ newFeature: false, featureId: 'hinge' }), objects);
    expect(result.ok && result.body.annotation_params).toEqual({ frame_id: 'v:3', pixels: [[10.25, 20.5]], sigma_px: 2, feature_id: 'hinge' });
  });

  it('reports what is wrong', () => {
    const errorsOf = (d: AnnotationDetails, tool = point, dr = draft) => {
      const r = buildAnnotationRequest(dr, tool, d, objects);
      return r.ok ? {} : r.errors;
    };
    expect(errorsOf(details({ objectId: 'bad id!' }))).toHaveProperty('objectId');
    expect(errorsOf(details({ sigmaPx: '0' }))).toHaveProperty('sigmaPx');
    expect(errorsOf(details({ newFeature: false, featureId: 'nope' }))).toEqual({ featureId: 'Pick a feature' });
    expect(errorsOf(details({ newFeature: false, featureId: 'side' }))).toEqual({ featureId: 'That feature is a edge_line' });
    expect(errorsOf(details({ featureId: 'hinge' }))).toEqual({ featureId: 'This feature already exists' });
    expect(errorsOf(details({ featureId: 'a b' }))).toHaveProperty('featureId');
    expect(errorsOf(details({ free: false, geometry: { offset: ['x', '0', '0'] } }))).toEqual({ 'geometry.offset': 'Enter a number' });
    expect(errorsOf(details(), edge, { ...draft, type: 'edge_line' })).toEqual({ pixels: 'Needs 2 point(s)' });
  });
});

describe('hitTestAnnotations', () => {
  const make = (id: string, pixels: [number, number][]): Annotation => ({ annotation_id: id, object_id: 'o', feature_id: 'f', annotation_type: 'x', frame_id: 'v:0', file_id: 'v', pixels, sigma_px: 2 });
  const list = [make('p', [[100, 100]]), make('line', [[200, 100], [300, 100]]), make('q', [[104, 100]])];

  it('finds the nearest annotation within the tolerance (points and segments)', () => {
    expect(hitTestAnnotations(list, [99, 100], 5)?.annotation_id).toBe('p');
    expect(hitTestAnnotations(list, [103.5, 101], 5)?.annotation_id).toBe('q');
    expect(hitTestAnnotations(list, [250, 104], 5)?.annotation_id).toBe('line');
    expect(hitTestAnnotations(list, [250, 110], 5)).toBeNull();
    expect(hitTestAnnotations([], [0, 0], 5)).toBeNull();
  });
});
