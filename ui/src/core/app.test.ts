import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FakeApi, type FakeApiOptions } from '../adapters/fake-api';
import { createApp, type App } from './app';
import type { AnnotationDetails } from './annotation-request';
import { ApiError } from './api-port';
import { emptyCameraObservationForm, emptyScaleObservationForm } from './observations';
import { currentFrameId, currentVideo, isSolutionStale, isSolveRunning } from './selectors';

let api: FakeApi;
let app: App;
const state = () => app.store.getState();
/** Let pending promises and timers of the fake run. */
const settle = (ms = 0) => vi.advanceTimersByTimeAsync(ms);

async function start(options: FakeApiOptions = {}, preferred?: string) {
  api = new FakeApi({ tickMs: 50, solveDurationMs: 200, processingSpeed: 20, uploadFrameCount: 40, ...options });
  app = createApp(api, { thumbnailBatchMs: 0, solvePollMs: 100 });
  await app.actions.init(preferred);
  await settle();
}

const freePoint: AnnotationDetails = { objectId: 'rock', newFeature: true, featureId: '', free: true, geometry: {}, sigmaPx: '2' };

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  app?.actions.dispose();
  api?.dispose();
  vi.useRealTimers();
});

describe('init and video selection', () => {
  it('loads capabilities and videos and selects the first video', async () => {
    await start();
    const s = state();
    expect(s.phase).toBe('ready');
    expect(s.capabilities?.annotation_types.map((t) => t.type)).toEqual(['point_feature', 'edge_line', 'cylinder_silhouette']);
    expect(s.videos.map((v) => v.file_id)).toEqual(['demo-walk', 'demo-orbit']);
    expect(s.currentFileId).toBe('demo-walk');
    expect(s.framesAvailable).toBe(360);
    expect(s.frameIds[359]).toBe('demo-walk:359');
    expect(s.trails).toHaveLength(2);
    expect(s.solution?.solve_id).toBeNull();
    expect(s.solution?.frames).toHaveLength(360);
    expect(s.annotations.length).toBeGreaterThan(0);
    expect(s.objects.map((o) => o.object_id)).toContain('survey-marker');
  });

  it('honours a preferred video and resets per-video state on switching', async () => {
    await start({}, 'demo-orbit');
    expect(state().currentFileId).toBe('demo-orbit');
    expect(state().framesAvailable).toBe(2400);
    expect(state().annotations).toEqual([]);
    app.actions.selectFrame(100);
    await app.actions.selectVideo('demo-walk');
    await settle();
    expect(state().selectedFrameIndex).toBe(0);
    expect(state().framesAvailable).toBe(360);
    expect(currentVideo(state())?.camera_model_type).toBe('equirect_360');
  });

  it('drops late answers of a video that is no longer selected', async () => {
    await start();
    const slow = app.actions.selectVideo('demo-orbit');
    const fast = app.actions.selectVideo('demo-walk');
    await Promise.all([slow, fast]);
    await settle();
    expect(state().currentFileId).toBe('demo-walk');
    expect(state().framesAvailable).toBe(360);
    expect(state().trails.every((t) => t.trail_id.startsWith('demo-walk'))).toBe(true);
  });

  it('works without any video', async () => {
    await start({ seedDemo: false });
    expect(state().phase).toBe('ready');
    expect(state().currentFileId).toBeNull();
    expect(app.actions.thumbnailUrl(0)).toBeNull();
    expect(app.actions.exportUrl('json')).toBeNull();
  });

  it('reports an unreachable server', async () => {
    api = new FakeApi();
    vi.spyOn(api, 'getCapabilities').mockRejectedValue(new ApiError('boom', 0));
    app = createApp(api);
    await app.actions.init();
    expect(state().phase).toBe('error');
    expect(state().notices.at(-1)?.message).toContain('boom');
  });
});

describe('authentication', () => {
  it('asks for a token on 401 and continues once it is provided', async () => {
    await start({ requireToken: 'secret' });
    expect(state().authRequired).toBe(true);
    expect(state().videos).toEqual([]);
    await app.actions.provideToken('wrong');
    expect(state().authRequired).toBe(true);
    await app.actions.provideToken(' secret ');
    await settle();
    expect(state().authRequired).toBe(false);
    expect(state().phase).toBe('ready');
    expect(state().framesAvailable).toBe(360);
  });
});

describe('frame selection', () => {
  beforeEach(() => start());

  it('is one clamped value', () => {
    app.actions.selectFrame(42);
    expect(state().selectedFrameIndex).toBe(42);
    expect(currentFrameId(state())).toBe('demo-walk:42');
    app.actions.selectFrame(99999);
    expect(state().selectedFrameIndex).toBe(359);
    app.actions.selectFrame(-5);
    expect(state().selectedFrameIndex).toBe(0);
    app.actions.selectFrame(10.6);
    expect(state().selectedFrameIndex).toBe(11);
  });

  it('steps and selects by frame id', () => {
    app.actions.selectFrame(10);
    app.actions.stepFrame(1);
    app.actions.stepFrame(10);
    expect(state().selectedFrameIndex).toBe(21);
    app.actions.stepFrame(-100);
    expect(state().selectedFrameIndex).toBe(0);
    app.actions.selectFrameById('demo-walk:200');
    expect(state().selectedFrameIndex).toBe(200);
    app.actions.selectFrameById('nope:1');
    expect(state().selectedFrameIndex).toBe(200);
  });

  it('gives image URLs for available frames', () => {
    expect(app.actions.thumbnailUrl(3)).toMatch(/^data:image\/svg\+xml/);
    expect(app.actions.frameUrl(3)).toMatch(/^data:image\/svg\+xml/);
    expect(app.actions.frameUrl(4000)).toBeNull();
  });
});

describe('annotating', () => {
  beforeEach(() => start());

  it('point: one click completes the draft, commit stores it and bumps the revision', async () => {
    const before = currentVideo(state())!.revision;
    app.actions.selectFrame(12);
    app.actions.startAnnotation('point_feature');
    app.actions.addDraftPoint([100.25, 200.75]);
    expect(state().draft).toEqual({ type: 'point_feature', frameId: 'demo-walk:12', frameIndex: 12, pixels: [[100.25, 200.75]], stage: 'details' });
    app.actions.addDraftPoint([1, 1]); // ignored while the form is open
    expect(state().draft?.pixels).toHaveLength(1);

    const count = state().annotations.length;
    const result = await app.actions.commitAnnotation(freePoint);
    expect(result).toEqual({ ok: true });
    const s = state();
    expect(s.draft).toBeNull();
    expect(s.toolType).toBe('point_feature'); // the tool stays active for the next one
    expect(s.annotations).toHaveLength(count + 1);
    const created = s.annotations.at(-1)!;
    expect(created).toMatchObject({ object_id: 'rock', frame_id: 'demo-walk:12', pixels: [[100.25, 200.75]], sigma_px: 2 });
    expect(s.selectedAnnotationId).toBe(created.annotation_id);
    expect(s.lastObjectId).toBe('rock');
    expect(s.objects.find((o) => o.object_id === 'rock')?.features[0]).toMatchObject({ free: true, geometry: null });
    expect(currentVideo(s)!.revision).toBeGreaterThan(before);
  });

  it('edge line: two clicks, with known geometry', async () => {
    app.actions.startAnnotation('edge_line');
    app.actions.addDraftPoint([10, 10]);
    expect(state().draft?.stage).toBe('placing');
    app.actions.addDraftPoint([20, 30]);
    expect(state().draft?.stage).toBe('details');
    const result = await app.actions.commitAnnotation({
      objectId: 'wall', newFeature: true, featureId: 'corner', free: false, sigmaPx: '3',
      geometry: { point: ['0', '0', '0'], direction: ['0', '0', '1'] },
    });
    expect(result.ok).toBe(true);
    expect(state().objects.find((o) => o.object_id === 'wall')?.features[0]).toMatchObject({ feature_id: 'corner', free: false, geometry: { point: [0, 0, 0], direction: [0, 0, 1] } });
  });

  it('keeps the draft and reports errors when the details are invalid', async () => {
    app.actions.startAnnotation('point_feature');
    app.actions.addDraftPoint([5, 5]);
    const result = await app.actions.commitAnnotation({ ...freePoint, objectId: 'not valid' });
    expect(result.ok).toBe(false);
    expect(state().draft?.stage).toBe('details');
    expect(state().committing).toBe(false);
  });

  it('surfaces server errors without losing the draft', async () => {
    app.actions.startAnnotation('point_feature');
    app.actions.addDraftPoint([5, 5]);
    vi.spyOn(api, 'addAnnotation').mockRejectedValueOnce(new ApiError('frame is gone', 404));
    expect(await app.actions.commitAnnotation(freePoint)).toEqual({ ok: false, errors: { form: 'frame is gone' } });
    expect(state().draft).not.toBeNull();
  });

  it('Esc cancels the draft first, then leaves the tool', () => {
    app.actions.startAnnotation('cylinder_silhouette');
    app.actions.addDraftPoint([1, 2]);
    app.actions.escape();
    expect(state().draft).toBeNull();
    expect(state().toolType).toBe('cylinder_silhouette');
    app.actions.escape();
    expect(state().toolType).toBeNull();
  });

  it('removes draft points one by one', () => {
    app.actions.startAnnotation('edge_line');
    app.actions.addDraftPoint([1, 2]);
    app.actions.addDraftPoint([3, 4]);
    app.actions.removeLastDraftPoint();
    expect(state().draft).toMatchObject({ pixels: [[1, 2]], stage: 'placing' });
    app.actions.removeLastDraftPoint();
    expect(state().draft).toBeNull();
  });

  it('a draft belongs to a frame: changing the frame abandons it', () => {
    app.actions.startAnnotation('edge_line');
    app.actions.addDraftPoint([1, 2]);
    app.actions.stepFrame(1);
    expect(state().draft).toBeNull();
    expect(state().toolType).toBe('edge_line');
  });

  it('ignores clicks without a tool and unknown tools', () => {
    app.actions.addDraftPoint([1, 2]);
    expect(state().draft).toBeNull();
    app.actions.startAnnotation('no_such_tool');
    expect(state().toolType).toBeNull();
  });

  it('deletes annotations and objects', async () => {
    const [first] = state().annotations;
    app.actions.selectAnnotation(first!.annotation_id);
    await app.actions.deleteAnnotation(first!.annotation_id);
    expect(state().annotations.some((a) => a.annotation_id === first!.annotation_id)).toBe(false);
    expect(state().selectedAnnotationId).toBeNull();

    await app.actions.deleteObject('survey-marker');
    expect(state().objects.some((o) => o.object_id === 'survey-marker')).toBe(false);
    expect(state().annotations.some((a) => a.object_id === 'survey-marker')).toBe(false);
  });
});

describe('observations', () => {
  beforeEach(() => start());

  it('adds a camera observation at the selected frame in radians', async () => {
    app.actions.selectFrame(7);
    const form = emptyCameraObservationForm();
    form.yaw = { enabled: true, valueDeg: '90', accuracyDeg: '1' };
    expect(await app.actions.addCameraObservation(form)).toEqual({ ok: true });
    const added = state().cameraObservations.at(-1)!;
    expect(added.frame_id).toBe('demo-walk:7');
    expect(added.yaw?.value).toBeCloseTo(Math.PI / 2);
    await app.actions.deleteCameraObservation(added.observation_id);
    expect(state().cameraObservations.some((o) => o.observation_id === added.observation_id)).toBe(false);
  });

  it('rejects an empty camera observation', async () => {
    const result = await app.actions.addCameraObservation(emptyCameraObservationForm());
    expect(result.ok).toBe(false);
  });

  it('adds and deletes a scale observation', async () => {
    const form = { ...emptyScaleObservationForm('survey-marker', 'lamp-post'), distance: '8.25' };
    expect(await app.actions.addScaleObservation(form)).toEqual({ ok: true });
    expect(state().scaleObservations).toHaveLength(1);
    expect(state().scaleObservations[0]).toMatchObject({ object_a_id: 'survey-marker', object_b_id: 'lamp-post', distance_a_b: 8.25 });
    await app.actions.deleteScaleObservation(state().scaleObservations[0]!.observation_id);
    expect(state().scaleObservations).toEqual([]);
  });
});

describe('solving', () => {
  beforeEach(() => start());

  it('runs with progress, then loads the solution; later changes make it stale', async () => {
    expect(isSolutionStale(currentVideo(state()))).toBe(false);
    await app.actions.requestSolve();
    expect(isSolveRunning(state())).toBe(true);
    await app.actions.requestSolve(); // a second request while running is ignored
    await settle(100);
    expect(state().solve?.status).toBe('running');
    expect(state().solve?.fraction).toBeGreaterThan(0);
    await settle(400);
    expect(state().solve?.status).toBe('done');
    const video = currentVideo(state())!;
    expect(video.solution_revision).toBe(video.revision);
    expect(state().solution?.solve_id).toBe(state().solve?.solve_id);
    expect(state().solution?.objects.length).toBeGreaterThan(0);
    expect(state().solution?.residuals.length).toBeGreaterThan(0);
    expect(isSolutionStale(video)).toBe(false);

    app.actions.startAnnotation('point_feature');
    app.actions.addDraftPoint([50, 60]);
    await app.actions.commitAnnotation(freePoint);
    expect(isSolutionStale(currentVideo(state()))).toBe(true);
  });

  it('falls back to polling when the event stream fails', async () => {
    vi.spyOn(api, 'subscribeSolve').mockImplementation((_id, handlers) => {
      void Promise.resolve().then(() => handlers.onError?.(new Error('no stream')));
      return () => {};
    });
    await app.actions.requestSolve();
    await settle(800);
    expect(state().solve?.status).toBe('done');
    expect(state().solution?.solve_id).not.toBeNull();
  });

  it('reports a failed solve', async () => {
    vi.spyOn(api, 'startSolve').mockResolvedValue({ solve_id: 'x', status: 'failed', stage: 'global', fraction: 0.5, file_ids: ['demo-walk'], error: 'diverged', summary: null });
    await app.actions.requestSolve();
    expect(state().solve?.status).toBe('failed');
    expect(state().notices.at(-1)?.message).toBe('Solve failed: diverged');
  });

  it('exposes the export URLs of the current video', () => {
    expect(app.actions.exportUrl('json')).toMatch(/^data:application\/json/);
    expect(app.actions.exportUrl('blender')).toMatch(/^data:text\/x-python/);
  });
});

describe('upload and processing', () => {
  it('creates the video, uploads, then follows processing: the range grows and trails arrive', async () => {
    await start();
    const input = { file_id: 'clip', camera_model_type: 'pinhole', camera_model_params: { cx: 960, cy: 540, f: 900 }, motion_type: 'handheld', velocity: 'fast' };
    const result = await app.actions.uploadVideo(input, new Blob(['x']), 'clip.mp4');
    expect(result).toEqual({ ok: true });
    await settle();
    expect(state().currentFileId).toBe('clip');
    expect(state().upload).toBeNull();
    expect(currentVideo(state())?.status).toBe('processing');
    expect(state().framesAvailable).toBe(0);
    expect(state().progress?.stage).toBe('queued');

    const seen: number[] = [];
    const etas: number[] = [];
    for (let i = 0; i < 60 && currentVideo(state())?.status !== 'ready'; i++) {
      await settle(50);
      seen.push(state().framesAvailable);
      const eta = state().progress?.eta_seconds;
      if (eta != null) etas.push(eta);
    }
    expect(currentVideo(state())?.status).toBe('ready');
    expect(seen.some((n) => n > 0 && n < 40)).toBe(true); // grew live
    expect([...seen].sort((a, b) => a - b)).toEqual(seen); // never shrinks
    expect(etas[0]).toBeGreaterThan(etas.at(-1)!);
    await settle(100);
    const s = state();
    expect(s.framesAvailable).toBe(40);
    expect(s.progress).toBeNull();
    expect(currentVideo(s)).toMatchObject({ width: 1920, height: 1080, frame_count: 40 });
    expect(s.trails).toHaveLength(2);
    expect(s.solution?.frames).toHaveLength(40);
    expect(s.frames).toHaveLength(40);
  });

  it('reports a rejected upload (duplicate id)', async () => {
    await start();
    const input = { file_id: 'demo-walk', camera_model_type: 'equirect_360', camera_model_params: {}, motion_type: 'handheld', velocity: 'fast' };
    const result = await app.actions.uploadVideo(input, new Blob(['x']));
    expect(result.ok).toBe(false);
    expect(state().upload).toBeNull();
    expect(state().currentFileId).toBe('demo-walk');
  });

  it('deletes a video and moves on to another one', async () => {
    await start();
    await app.actions.deleteVideo('demo-walk');
    await settle();
    expect(state().videos.map((v) => v.file_id)).toEqual(['demo-orbit']);
    expect(state().currentFileId).toBe('demo-orbit');
  });
});

describe('view and notices', () => {
  beforeEach(() => start());

  it('toggles view options and counts fit requests', () => {
    app.actions.setView({ showLoupe: false });
    expect(state().view.showLoupe).toBe(false);
    expect(state().view.showAnnotations).toBe(true);
    app.actions.requestFit('frame');
    app.actions.requestFit('3d');
    app.actions.requestFit('3d');
    expect([state().fitFrameRequest, state().fit3dRequest]).toEqual([1, 2]);
  });

  it('keeps a short list of notices that can be dismissed', () => {
    for (let i = 0; i < 8; i++) app.actions.notify('info', `n${i}`);
    expect(state().notices).toHaveLength(5);
    const id = state().notices[0]!.id;
    app.actions.dismissNotice(id);
    expect(state().notices.some((n) => n.id === id)).toBe(false);
  });
});
