import { describe, expect, it } from 'vitest';
import type { Annotation, Trail, Video } from './api-types';
import { RESIDUAL_COLORS, hexToRgb, residualSeverity, trailColor, NO_TRAIL_COLOR } from './colors';
import {
  annotatedFrameIndices, annotationsForFrame, cameraModelOf, currentFrameId, currentVideo, hasSolution, isProcessing,
  isSolutionStale, isSolveRunning, residualsByRef, trailAt, trailBoundaries, trailOrder, trailSegments,
} from './selectors';
import { initialState } from './state';

const video = (patch: Partial<Video> = {}): Video => ({
  file_id: 'v', filename: 'v.mp4', camera_model_type: 'pinhole', camera_model_params: { cx: 5, cy: 5, f: 10 }, motion_type: 'handheld', velocity: 'slow',
  status: 'ready', error: null, width: 10, height: 10, fps: 30, frame_count: 3, frames_available: 3, revision: 4, solution_revision: null, ...patch,
});
const trails: Trail[] = [
  { trail_id: 't1', start_index: 40, end_index: 99, frame_count: 60 },
  { trail_id: 't0', start_index: 0, end_index: 39, frame_count: 40 },
];
const annotation = (id: string, frame: string): Annotation => ({ annotation_id: id, object_id: 'o', feature_id: 'f', annotation_type: 'point_feature', frame_id: frame, file_id: 'v', pixels: [[1, 1]], sigma_px: 2 });

describe('selectors', () => {
  it('derive the current video and frame id from the selection', () => {
    const state = { ...initialState, videos: [video()], currentFileId: 'v', frameIds: ['v:0', 'v:1'], selectedFrameIndex: 1 };
    expect(currentVideo(state)?.file_id).toBe('v');
    expect(currentFrameId(state)).toBe('v:1');
    expect(currentVideo({ ...state, currentFileId: 'other' })).toBeNull();
    expect(currentFrameId({ ...state, selectedFrameIndex: 7 })).toBeNull();
  });

  it('poses are stale when the solution revision differs from the current revision', () => {
    expect(isSolutionStale(video({ solution_revision: null }))).toBe(false);
    expect(isSolutionStale(video({ revision: 4, solution_revision: 4 }))).toBe(false);
    expect(isSolutionStale(video({ revision: 5, solution_revision: 4 }))).toBe(true);
    expect(isSolutionStale(null)).toBe(false);
    expect(hasSolution(video({ solution_revision: 1 }))).toBe(true);
    expect(hasSolution(video())).toBe(false);
  });

  it('knows when work is in progress', () => {
    expect(isProcessing(video({ status: 'processing' }))).toBe(true);
    expect(isProcessing(video({ status: 'created' }))).toBe(true);
    expect(isProcessing(video())).toBe(false);
    const solve = { solve_id: 's', stage: '', fraction: 0, file_ids: [], error: null, summary: null };
    expect(isSolveRunning({ ...initialState, solve: { ...solve, status: 'running' } })).toBe(true);
    expect(isSolveRunning({ ...initialState, solve: { ...solve, status: 'done' } })).toBe(false);
    expect(isSolveRunning(initialState)).toBe(false);
  });

  it('filters annotations by frame and sums residuals per reference', () => {
    const list = [annotation('a1', 'v:0'), annotation('a2', 'v:1'), annotation('a3', 'v:1')];
    expect(annotationsForFrame(list, 'v:1').map((a) => a.annotation_id)).toEqual(['a2', 'a3']);
    expect(annotationsForFrame(list, null)).toEqual([]);
    const map = residualsByRef([
      { ref_id: 'c1', kind: 'camera_observation', type: 'camera_position', chi2: 1 },
      { ref_id: 'c1', kind: 'camera_observation', type: 'camera_yaw', chi2: 2.5 },
      { ref_id: 'a1', kind: 'annotation', type: 'point_feature', chi2: 9 },
    ]);
    expect(map.get('c1')).toBe(3.5);
    expect(map.get('a1')).toBe(9);
    expect(residualsByRef(undefined).size).toBe(0);
  });

  it('builds the camera model of a probed video only', () => {
    expect(cameraModelOf(video())?.project([0, 0, 1])).toEqual([5, 5]);
    expect(cameraModelOf(video({ width: null, height: null }))).toBeNull();
    expect(cameraModelOf(null)).toBeNull();
  });

  it('orders trails along the video, with boundaries and colours', () => {
    expect(trailOrder(trails)).toEqual(['t0', 't1']);
    expect(trailSegments(trails).map((t) => t.color)).toEqual([trailColor(0), trailColor(1)]);
    expect(trailBoundaries(trails)).toEqual([40]);
    expect(trailBoundaries([])).toEqual([]);
    expect(trailAt(trails, 39)?.trailId).toBe('t0');
    expect(trailAt(trails, 40)?.trailId).toBe('t1');
    expect(trailAt(trails, 100)).toBeNull();
  });

  it('marks frames that carry annotations or observations', () => {
    const marks = annotatedFrameIndices({
      frameIds: ['v:0', 'v:1', 'v:2', 'v:3'],
      annotations: [annotation('a', 'v:2'), annotation('b', 'v:2')],
      cameraObservations: [{ observation_id: 'c', frame_id: 'v:0', file_id: 'v' }],
    });
    expect(marks).toEqual([0, 2]);
  });
});

describe('colours', () => {
  it('cycles trail colours and has one for "no trail"', () => {
    expect(trailColor(0)).not.toBe(trailColor(1));
    expect(trailColor(8)).toBe(trailColor(0));
    expect(trailColor(-1)).toBe(NO_TRAIL_COLOR);
    expect(hexToRgb('#ff0080')).toEqual([1, 0, 128 / 255]);
  });

  it('grades residuals so bad annotations stand out', () => {
    expect(residualSeverity(0.5)).toBe('ok');
    expect(residualSeverity(4)).toBe('ok');
    expect(residualSeverity(9)).toBe('warn');
    expect(residualSeverity(400)).toBe('bad');
    expect(residualSeverity(Number.NaN)).toBe('ok');
    expect(new Set(Object.values(RESIDUAL_COLORS)).size).toBe(3);
  });
});
