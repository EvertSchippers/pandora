import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, UnauthorizedError } from '../core/api-port';
import type { Progress, Solve, ThumbnailEvent } from '../core/api-types';
import { createCameraModel } from '../core/camera-models';
import { residualSeverity } from '../core/colors';
import { poseApply, poseInverse, sim3ComposePose } from '../core/math';
import { FakeApi } from './fake-api';

let api: FakeApi;
beforeEach(() => {
  vi.useFakeTimers();
  api = new FakeApi({ tickMs: 50, solveDurationMs: 200, processingSpeed: 20, uploadFrameCount: 30 });
});
afterEach(() => {
  api.dispose();
  vi.useRealTimers();
});

async function solve(fileIds?: string[]): Promise<Solve> {
  const started = await api.startSolve(fileIds);
  await vi.advanceTimersByTimeAsync(400);
  return api.getSolve(started.solve_id);
}

describe('FakeApi demo data', () => {
  it('has ready demo videos with frames, trails and immutable image URLs', async () => {
    const videos = await api.listVideos();
    expect(videos.map((v) => [v.file_id, v.status, v.camera_model_type])).toEqual([
      ['demo-walk', 'ready', 'equirect_360'],
      ['demo-orbit', 'ready', 'pinhole'],
    ]);
    const frames = await api.listFrames('demo-walk');
    expect(frames).toHaveLength(360);
    expect(frames[30]).toEqual({ frame_id: 'demo-walk:30', index: 30, timestamp: 1, trail_id: 'demo-walk-t0' });
    const trails = await api.listTrails('demo-walk');
    expect(trails.map((t) => [t.start_index, t.end_index, t.frame_count])).toEqual([[0, 215, 216], [216, 359, 144]]);
    expect(api.thumbnailUrl('demo-walk:3')).toBe(api.thumbnailUrl('demo-walk:3'));
    expect(api.frameUrl('demo-walk:3')).not.toBe(api.thumbnailUrl('demo-walk:3'));
    expect(decodeURIComponent(api.frameUrl('demo-walk:3'))).toContain('width="3840" height="1920"');
  });

  it('replays all thumbnails of a ready video, then ends the stream', async () => {
    const events: ThumbnailEvent[] = [];
    const onEnd = vi.fn();
    api.subscribeThumbnails('demo-walk', { onEvent: (e) => events.push(e), onEnd });
    expect(events).toHaveLength(0); // never synchronous
    await vi.advanceTimersByTimeAsync(0);
    expect(events).toHaveLength(360);
    expect(events[5]).toMatchObject({ frame_id: 'demo-walk:5', index: 5 });
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it('answers 404 / 409 / 422 like the server would', async () => {
    await expect(api.getVideo('nope')).rejects.toMatchObject({ status: 404 });
    await expect(api.createVideo({ file_id: 'demo-walk', camera_model_type: 'pinhole', camera_model_params: {}, motion_type: 'handheld', velocity: 'slow' })).rejects.toMatchObject({ status: 409 });
    await expect(api.addAnnotation('o', { annotation_type: 'point_feature', annotation_params: { frame_id: 'demo-walk:0', pixels: [[1, 1]] } })).rejects.toThrow(/geometry is required/);
    await expect(api.addAnnotation('o', { annotation_type: 'edge_line', annotation_params: { frame_id: 'demo-walk:0', pixels: [[1, 1]], free: true } })).rejects.toBeInstanceOf(ApiError);
    await expect(api.addCameraObservation('demo-walk:0', {})).rejects.toMatchObject({ status: 422 });
  });

  it('requires the token when configured', async () => {
    const secured = new FakeApi({ requireToken: 't0k' });
    await expect(secured.listVideos()).rejects.toBeInstanceOf(UnauthorizedError);
    secured.setAuthToken('t0k');
    await expect(secured.listVideos()).resolves.toHaveLength(2);
  });
});

describe('FakeApi revisions', () => {
  it('bumps the affected video on annotation changes and all videos on object-level changes', async () => {
    const revisions = async () => Object.fromEntries((await api.listVideos()).map((v) => [v.file_id, v.revision]));
    const start = await revisions();
    const a = await api.addAnnotation('survey-marker', { annotation_type: 'point_feature', annotation_params: { frame_id: 'demo-walk:10', pixels: [[5, 5]], feature_id: 'sm-top' } });
    expect(await revisions()).toEqual({ 'demo-walk': start['demo-walk']! + 1, 'demo-orbit': start['demo-orbit'] });
    await api.deleteAnnotation(a.annotation_id);
    await api.addScaleObservation({ object_a_id: 'shed', object_a_offset: [0, 0, 0], object_b_id: 'lamp-post', object_b_offset: [0, 0, 0], distance_a_b: 3 });
    expect(await revisions()).toEqual({ 'demo-walk': start['demo-walk']! + 3, 'demo-orbit': start['demo-orbit']! + 1 });
  });
});

describe('FakeApi solve', () => {
  it('before a solve only trail-local poses exist (identity S_world_trail)', async () => {
    const solution = await api.getSolution('demo-walk');
    expect(solution).toMatchObject({ solve_id: null, revision: null, stale: false, objects: [], residuals: [] });
    expect(solution.frames).toHaveLength(360);
    expect(solution.trails.every((t) => t.S_world_trail.s === 1)).toBe(true);
    // the central frame of the first trail is the trail origin
    const central = solution.frames.find((f) => f.index === 107)!;
    expect(Math.hypot(...central.T_world_frame.t)).toBeCloseTo(0);
  });

  it('streams progress and produces world poses with T_world_frame = S_world_trail ∘ T_trail_frame', async () => {
    const initial = await api.getSolution('demo-walk');
    const events: Solve[] = [];
    const started = await api.startSolve(['demo-walk']);
    api.subscribeSolve(started.solve_id, { onEvent: (s) => events.push(s) });
    await vi.advanceTimersByTimeAsync(400);
    expect(events.at(-1)?.status).toBe('done');
    expect(events.some((e) => e.status === 'running' && e.fraction > 0 && e.fraction < 1)).toBe(true);

    const solution = await api.getSolution('demo-walk');
    const video = await api.getVideo('demo-walk');
    expect(solution.solve_id).toBe(started.solve_id);
    expect(solution.revision).toBe(video.revision);
    expect(video.solution_revision).toBe(video.revision);
    const S = solution.trails[0]!.S_world_trail;
    for (const index of [0, 50, 215]) {
      const world = solution.frames.find((f) => f.index === index)!.T_world_frame;
      const local = initial.frames.find((f) => f.index === index)!.T_world_frame;
      const composed = sim3ComposePose(S, local);
      composed.t.forEach((v, i) => expect(v).toBeCloseTo(world.t[i]!, 6));
    }
  });

  it('reports honest residuals: accurate annotations are fine, the sloppy one stands out', async () => {
    await solve(['demo-walk']);
    const solution = await api.getSolution('demo-walk');
    const annotations = await api.listAnnotations({ file_id: 'demo-walk' });
    const byId = new Map(solution.residuals.map((r) => [r.ref_id, r.chi2]));
    const severities = annotations.map((a) => residualSeverity(byId.get(a.annotation_id) ?? Number.NaN));
    expect(severities.filter((s) => s === 'bad')).toHaveLength(1);
    expect(severities.filter((s) => s === 'ok')).toHaveLength(annotations.length - 1);
    const sloppy = annotations[severities.indexOf('bad')]!;
    expect(sloppy).toMatchObject({ feature_id: 'sm-top', frame_id: 'demo-walk:180' });
    expect(solution.residuals.some((r) => r.kind === 'camera_observation')).toBe(true);
    expect(solution.gauge_notes).toContain('scale is arbitrary: no scale or position observation');
  });

  it('solved features reproject onto their annotations', async () => {
    await solve(['demo-walk']);
    const solution = await api.getSolution('demo-walk');
    const model = createCameraModel('equirect_360', {}, 3840, 1920)!;
    const annotation = (await api.listAnnotations({ frame_id: 'demo-walk:40' })).find((a) => a.feature_id === 'sm-base')!;
    const frame = solution.frames.find((f) => f.index === 40)!;
    const object = solution.objects.find((o) => o.object_id === 'survey-marker')!;
    const feature = solution.features.find((f) => f.feature_id === 'sm-base')!;
    const world = poseApply(object.T_world_object, feature.geometry.offset as [number, number, number]);
    const pixel = model.project(poseApply(poseInverse(frame.T_world_frame), world))!;
    expect(pixel[0]).toBeCloseTo(annotation.pixels[0]![0], 6);
    expect(pixel[1]).toBeCloseTo(annotation.pixels[0]![1], 6);
  });

  it('estimates free features and marks the solution stale after changes', async () => {
    const created = await api.addAnnotation('rock', { annotation_type: 'point_feature', annotation_params: { frame_id: 'demo-walk:20', pixels: [[1900, 1400]], free: true } });
    await solve(['demo-walk']);
    let solution = await api.getSolution('demo-walk');
    expect(solution.stale).toBe(false);
    expect(solution.objects.some((o) => o.object_id === 'rock')).toBe(true);
    expect(solution.features.find((f) => f.feature_id === created.feature_id)?.geometry).toHaveProperty('offset');
    expect(solution.residuals.find((r) => r.ref_id === created.annotation_id)?.chi2).toBeCloseTo(0);

    await api.deleteAnnotation(created.annotation_id);
    solution = await api.getSolution('demo-walk');
    expect(solution.stale).toBe(true);
    const video = await api.getVideo('demo-walk');
    expect(video.solution_revision).not.toBe(video.revision);
  });

  it('solves all ready videos by default', async () => {
    const done = await solve();
    expect(done.status).toBe('done');
    expect(done.file_ids).toEqual(['demo-walk', 'demo-orbit']);
    expect((await api.getVideo('demo-orbit')).solution_revision).not.toBeNull();
  });
});

describe('FakeApi processing simulation', () => {
  it('goes through the stages with a growing thumbnail stream, an ETA and trails after the cut', async () => {
    api.dispose();
    api = new FakeApi({ tickMs: 50, processingSpeed: 4, uploadFrameCount: 30 }); // slow enough to see every stage
    await api.createVideo({ file_id: 'up', camera_model_type: 'equirect_360', camera_model_params: {}, motion_type: 'stable_level', velocity: 'slow' });
    expect((await api.getVideo('up')).status).toBe('created');
    const onProgress = vi.fn();
    const uploaded = await api.uploadVideoContent('up', new Blob(['abc']), { filename: 'up.mp4', onProgress });
    expect(onProgress).toHaveBeenCalledWith(1);
    expect(uploaded).toMatchObject({ status: 'processing', filename: 'up.mp4', width: null, frames_available: 0 });

    const progress: Progress[] = [];
    const thumbs: ThumbnailEvent[] = [];
    const progressEnd = vi.fn();
    const thumbsEnd = vi.fn();
    api.subscribeProgress('up', { onEvent: (p) => progress.push(p), onEnd: progressEnd });
    api.subscribeThumbnails('up', { onEvent: (t) => thumbs.push(t), onEnd: thumbsEnd });
    await vi.advanceTimersByTimeAsync(0);
    expect(progress[0]).toMatchObject({ stage: 'queued' });
    expect(await api.listTrails('up')).toEqual([]);

    let sawPartial = false;
    for (let i = 0; i < 100 && progressEnd.mock.calls.length === 0; i++) {
      await vi.advanceTimersByTimeAsync(50);
      if (thumbs.length > 0 && thumbs.length < 30) sawPartial = true;
    }
    expect(sawPartial).toBe(true);
    expect(thumbs.map((t) => t.index)).toEqual(Array.from({ length: 30 }, (_, i) => i));
    expect(thumbsEnd).toHaveBeenCalledOnce();
    const stages = [...new Set(progress.map((p) => p.stage))];
    expect(stages).toEqual(['queued', 'probe', 'decode', 'track', 'cut', 'init', 'done']);
    const fractions = progress.map((p) => p.fraction);
    expect([...fractions].sort((a, b) => a - b)).toEqual(fractions);
    expect(progress.find((p) => p.stage === 'decode')?.eta_seconds).toBeGreaterThan(0);
    expect(await api.getVideo('up')).toMatchObject({ status: 'ready', width: 3840, height: 1920, frame_count: 30, frames_available: 30 });
    expect(await api.listTrails('up')).toHaveLength(2);
    await expect(api.startSolve(['up'])).resolves.toMatchObject({ status: 'queued' });
  });

  it('refuses to solve a video that is still processing', async () => {
    await api.createVideo({ file_id: 'up', camera_model_type: 'pinhole', camera_model_params: {}, motion_type: 'handheld', velocity: 'slow' });
    await expect(api.startSolve(['up'])).rejects.toMatchObject({ status: 409 });
  });
});
