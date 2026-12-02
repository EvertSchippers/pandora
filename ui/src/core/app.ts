// The application core: one store + the use-cases that change it. No React, no DOM, no three.js;
// all I/O goes through the ApiPort that is passed in.
import { createStore, type StoreApi } from 'zustand/vanilla';
import { UnauthorizedError, type ApiPort, type Unsubscribe } from './api-port';
import type { Pixel, PoseExportFormat, Solve, ThumbnailEvent, Video, VideoCreate } from './api-types';
import { buildAnnotationRequest, type AnnotationDetails } from './annotation-request';
import { resolveAnnotationTools } from './annotation-tools';
import { buildCameraObservation, buildScaleObservation, type CameraObservationForm, type ScaleObservationForm } from './observations';
import { currentFrameId, currentVideo, isSolveRunning } from './selectors';
import { initialState, type AppState, type ViewOptions } from './state';

export interface AppOptions {
  /** Thumbnail stream events are applied in batches of this many ms (0 = immediately). */
  thumbnailBatchMs?: number;
  /** Poll interval used when the solve event stream is not available. */
  solvePollMs?: number;
}

export type ActionResult = { ok: true } | { ok: false; errors: Record<string, string> };
const OK: ActionResult = { ok: true };
const failed = (message: string): ActionResult => ({ ok: false, errors: { form: message } });

export interface App {
  store: StoreApi<AppState>;
  actions: AppActions;
}

export interface AppActions {
  /** Load capabilities and the video list; selects `preferredFileId` or the first video. */
  init(preferredFileId?: string | null): Promise<void>;
  /** Called with the token the user typed after a 401. */
  provideToken(token: string): Promise<void>;
  dispose(): void;

  refreshVideos(): Promise<void>;
  selectVideo(fileId: string | null): Promise<void>;
  uploadVideo(input: VideoCreate, content: Blob, filename?: string): Promise<ActionResult>;
  deleteVideo(fileId: string): Promise<void>;

  selectFrame(index: number): void;
  stepFrame(delta: number): void;
  selectFrameById(frameId: string): void;
  selectAnnotation(annotationId: string | null): void;

  /** Activate an annotation tool (null = navigate/select). */
  startAnnotation(type: string | null): void;
  /** A click on the frame while a tool is active. */
  addDraftPoint(pixel: Pixel): void;
  removeLastDraftPoint(): void;
  cancelDraft(): void;
  /** Esc: cancel the draft if there is one, otherwise leave the tool. */
  escape(): void;
  commitAnnotation(details: AnnotationDetails): Promise<ActionResult>;
  deleteAnnotation(annotationId: string): Promise<void>;
  deleteObject(objectId: string): Promise<void>;

  addCameraObservation(form: CameraObservationForm): Promise<ActionResult>;
  deleteCameraObservation(observationId: string): Promise<void>;
  addScaleObservation(form: ScaleObservationForm): Promise<ActionResult>;
  deleteScaleObservation(observationId: string): Promise<void>;

  requestSolve(): Promise<void>;
  /** URL of the pose export for the current video, or null when there is nothing to export. */
  exportUrl(format: PoseExportFormat): string | null;
  thumbnailUrl(frameIndex: number): string | null;
  frameUrl(frameIndex: number): string | null;

  setView(patch: Partial<ViewOptions>): void;
  /** View commands: fit the frame to its pane / reset the 3D camera. */
  requestFit(target: 'frame' | '3d'): void;
  notify(level: 'info' | 'error', message: string): void;
  dismissNotice(id: number): void;
}

export function createApp(api: ApiPort, options: AppOptions = {}): App {
  const { thumbnailBatchMs = 60, solvePollMs = 1500 } = options;
  const store = createStore<AppState>()(() => ({ ...initialState }));
  const get = store.getState;
  const set = store.setState;

  let noticeId = 0;
  let videoEpoch = 0; // bumps on every selectVideo so late answers for another video are dropped
  let videoSubscriptions: Unsubscribe[] = [];
  let solveSubscription: Unsubscribe | null = null;
  let solvePollTimer: ReturnType<typeof setTimeout> | null = null;
  let pendingThumbnails: ThumbnailEvent[] = [];
  let thumbnailTimer: ReturnType<typeof setTimeout> | null = null;
  let lastPreferred: string | null = null;
  let disposed = false;

  const notify = (level: 'info' | 'error', message: string) => {
    const id = ++noticeId;
    set((s) => ({ notices: [...s.notices.slice(-4), { id, level, message }] }));
  };

  const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

  /** Central error policy: 401 → ask for the token; everything else → a notice. */
  const report = (error: unknown, what: string) => {
    if (error instanceof UnauthorizedError) set({ authRequired: true });
    else notify('error', `${what}: ${messageOf(error)}`);
  };

  async function attempt<T>(what: string, fn: () => Promise<T>): Promise<T | undefined> {
    try {
      return await fn();
    } catch (error) {
      if (!disposed) report(error, what);
      return undefined;
    }
  }
  /** Like attempt, but silently yields undefined for non-auth errors (data that may not exist yet). */
  async function optional<T>(fn: () => Promise<T>): Promise<T | undefined> {
    try {
      return await fn();
    } catch (error) {
      if (error instanceof UnauthorizedError) set({ authRequired: true });
      return undefined;
    }
  }

  const upsertVideo = (video: Video) =>
    set((s) => ({
      videos: s.videos.some((v) => v.file_id === video.file_id)
        ? s.videos.map((v) => (v.file_id === video.file_id ? video : v))
        : [...s.videos, video],
    }));

  const closeVideoStreams = () => {
    videoSubscriptions.forEach((unsubscribe) => unsubscribe());
    videoSubscriptions = [];
    pendingThumbnails = [];
    if (thumbnailTimer) clearTimeout(thumbnailTimer);
    thumbnailTimer = null;
  };

  const flushThumbnails = () => {
    thumbnailTimer = null;
    if (pendingThumbnails.length === 0) return;
    const batch = pendingThumbnails;
    pendingThumbnails = [];
    set((s) => {
      const frameIds = s.frameIds.slice();
      for (const event of batch) frameIds[event.index] = event.frame_id;
      let available = s.framesAvailable;
      while (frameIds[available] !== undefined) available++;
      return { frameIds, framesAvailable: available };
    });
  };

  const onThumbnail = (event: ThumbnailEvent) => {
    pendingThumbnails.push(event);
    if (thumbnailBatchMs <= 0) flushThumbnails();
    else if (!thumbnailTimer) thumbnailTimer = setTimeout(flushThumbnails, thumbnailBatchMs);
  };

  async function refreshVideo(fileId: string): Promise<Video | undefined> {
    const video = await optional(() => api.getVideo(fileId));
    if (video) upsertVideo(video);
    return video;
  }

  /** Frames, trails and the solution of the current video (any of them may not exist yet). */
  async function loadFrameData(fileId: string, epoch: number): Promise<void> {
    const [frames, trails, solution] = await Promise.all([
      optional(() => api.listFrames(fileId)),
      optional(() => api.listTrails(fileId)),
      optional(() => api.getSolution(fileId)),
    ]);
    if (epoch !== videoEpoch) return;
    set((s) => {
      const patch: Partial<AppState> = {};
      if (frames) {
        patch.frames = frames;
        const frameIds = s.frameIds.slice();
        for (const f of frames) frameIds[f.index] = f.frame_id;
        patch.frameIds = frameIds;
      }
      if (trails) patch.trails = trails;
      if (solution) patch.solution = solution;
      return patch;
    });
  }

  async function loadAnnotationData(fileId: string | null, epoch: number): Promise<void> {
    const [objects, scaleObservations, annotations, cameraObservations] = await Promise.all([
      attempt('Loading objects', () => api.listObjects()),
      attempt('Loading scale observations', () => api.listScaleObservations()),
      fileId ? attempt('Loading annotations', () => api.listAnnotations({ file_id: fileId })) : Promise.resolve([]),
      fileId ? attempt('Loading camera observations', () => api.listCameraObservations(fileId)) : Promise.resolve([]),
    ]);
    if (epoch !== videoEpoch) return;
    set((s) => ({
      objects: objects ?? s.objects,
      scaleObservations: scaleObservations ?? s.scaleObservations,
      annotations: annotations ?? s.annotations,
      cameraObservations: cameraObservations ?? s.cameraObservations,
    }));
  }

  /** After a mutation: revisions changed (possibly of every video) and lists are out of date. */
  async function reloadAfterMutation(): Promise<void> {
    const epoch = videoEpoch;
    await Promise.all([actions.refreshVideos(), loadAnnotationData(get().currentFileId, epoch)]);
  }

  function watchProgress(fileId: string, epoch: number): void {
    let lastStage = '';
    const finish = async () => {
      if (epoch !== videoEpoch) return;
      await refreshVideo(fileId);
      await loadFrameData(fileId, epoch);
      if (epoch === videoEpoch) set({ progress: null });
    };
    const unsubscribe = api.subscribeProgress(fileId, {
      onEvent(progress) {
        if (epoch !== videoEpoch) return;
        set({ progress });
        if (progress.stage === 'done' || progress.stage === 'failed') {
          void finish();
        } else if (progress.stage !== lastStage) {
          // Size, frame count and trails become known as the stages pass.
          void refreshVideo(fileId);
          if (lastStage !== '') void loadFrameData(fileId, epoch);
        }
        lastStage = progress.stage;
      },
      onEnd: () => void finish(),
      onError: () => void finish(),
    });
    videoSubscriptions.push(unsubscribe);
  }

  const stopSolveWatch = () => {
    solveSubscription?.();
    solveSubscription = null;
    if (solvePollTimer) clearTimeout(solvePollTimer);
    solvePollTimer = null;
  };

  async function onSolveUpdate(solve: Solve): Promise<void> {
    if (get().solve?.solve_id !== solve.solve_id) return;
    set({ solve });
    if (solve.status !== 'done' && solve.status !== 'failed') return;
    stopSolveWatch();
    if (solve.status === 'failed') {
      notify('error', `Solve failed: ${solve.error ?? 'unknown error'}`);
      return;
    }
    const epoch = videoEpoch;
    const fileId = get().currentFileId;
    await actions.refreshVideos();
    if (fileId && epoch === videoEpoch) {
      const solution = await attempt('Loading the solution', () => api.getSolution(fileId));
      if (solution && epoch === videoEpoch) set({ solution });
    }
  }

  function watchSolve(solveId: string): void {
    stopSolveWatch();
    const poll = () => {
      solvePollTimer = setTimeout(async () => {
        const solve = await attempt('Solve status', () => api.getSolve(solveId));
        if (!solve) return;
        await onSolveUpdate(solve);
        if (solve.status === 'queued' || solve.status === 'running') poll();
      }, solvePollMs);
    };
    solveSubscription = api.subscribeSolve(solveId, {
      onEvent: (solve) => void onSolveUpdate(solve),
      onEnd() {
        // The stream closed; make sure the final state was seen.
        if (isSolveRunning(get())) poll();
      },
      onError() {
        if (isSolveRunning(get())) poll();
      },
    });
  }

  const clampFrame = (index: number): number => {
    const max = Math.max(0, get().framesAvailable - 1);
    return Math.min(max, Math.max(0, Math.round(Number.isFinite(index) ? index : 0)));
  };

  const actions: AppActions = {
    async init(preferredFileId = null) {
      lastPreferred = preferredFileId ?? lastPreferred;
      set({ phase: 'loading' });
      try {
        const [capabilities, videos] = await Promise.all([api.getCapabilities(), api.listVideos()]);
        if (disposed) return;
        set({ capabilities, videos, phase: 'ready', authRequired: false });
        // version stamps are informational: never block or fail the start-up on them
        void api.getHealth().then((health) => { if (!disposed) set({ health }); }, () => undefined);
        const wanted = videos.find((v) => v.file_id === lastPreferred) ?? videos[0];
        await actions.selectVideo(wanted?.file_id ?? null);
      } catch (error) {
        if (disposed) return;
        if (error instanceof UnauthorizedError) set({ authRequired: true, phase: 'loading' });
        else {
          set({ phase: 'error' });
          notify('error', `Cannot reach the server: ${messageOf(error)}`);
        }
      }
    },

    async provideToken(token) {
      api.setAuthToken(token.trim() === '' ? null : token.trim());
      set({ authRequired: false });
      await actions.init(get().currentFileId);
    },

    dispose() {
      disposed = true;
      closeVideoStreams();
      stopSolveWatch();
    },

    async refreshVideos() {
      const videos = await attempt('Loading videos', () => api.listVideos());
      if (videos) set({ videos });
    },

    async selectVideo(fileId) {
      const epoch = ++videoEpoch;
      closeVideoStreams();
      set({
        currentFileId: fileId,
        frameIds: [],
        framesAvailable: 0,
        frames: [],
        trails: [],
        progress: null,
        selectedFrameIndex: 0,
        selectedAnnotationId: null,
        draft: null,
        solution: null,
        annotations: [],
        cameraObservations: [],
      });
      if (fileId == null) {
        await loadAnnotationData(null, epoch);
        return;
      }
      videoSubscriptions.push(
        api.subscribeThumbnails(fileId, {
          onEvent: (event) => {
            if (epoch === videoEpoch) onThumbnail(event);
          },
          onEnd: () => {
            if (epoch === videoEpoch) flushThumbnails();
          },
        }),
      );
      const video = await attempt('Loading the video', () => api.getVideo(fileId));
      if (epoch !== videoEpoch) return;
      if (video) {
        upsertVideo(video);
        if (video.status === 'processing' || video.status === 'created') watchProgress(fileId, epoch);
      }
      await Promise.all([loadFrameData(fileId, epoch), loadAnnotationData(fileId, epoch)]);
    },

    async uploadVideo(input, content, filename) {
      if (get().upload) return failed('Another upload is still running');
      set({ upload: { fileId: input.file_id, fraction: 0 } });
      try {
        const created = await api.createVideo(input);
        upsertVideo(created);
        const video = await api.uploadVideoContent(input.file_id, content, {
          filename,
          onProgress: (fraction) => set((s) => (s.upload ? { upload: { fileId: input.file_id, fraction } } : {})),
        });
        upsertVideo(video);
      } catch (error) {
        set({ upload: null });
        if (error instanceof UnauthorizedError) set({ authRequired: true });
        void actions.refreshVideos();
        return failed(messageOf(error));
      }
      set({ upload: null });
      await actions.selectVideo(input.file_id);
      return OK;
    },

    async deleteVideo(fileId) {
      const done = await attempt('Deleting the video', async () => {
        await api.deleteVideo(fileId);
        return true;
      });
      if (!done) return;
      const wasCurrent = get().currentFileId === fileId;
      set((s) => ({ videos: s.videos.filter((v) => v.file_id !== fileId) }));
      if (wasCurrent) await actions.selectVideo(get().videos[0]?.file_id ?? null);
    },

    selectFrame(index) {
      const next = clampFrame(index);
      const s = get();
      if (next === s.selectedFrameIndex) return;
      // A draft belongs to one frame: moving on abandons it (the tool stays active).
      set({ selectedFrameIndex: next, draft: null, selectedAnnotationId: null });
    },

    stepFrame(delta) {
      actions.selectFrame(get().selectedFrameIndex + delta);
    },

    selectFrameById(frameId) {
      const index = get().frameIds.indexOf(frameId);
      if (index >= 0) actions.selectFrame(index);
    },

    selectAnnotation(annotationId) {
      set({ selectedAnnotationId: annotationId });
    },

    startAnnotation(type) {
      const tools = resolveAnnotationTools(get().capabilities);
      if (type != null && !tools.some((t) => t.type === type)) return;
      set({ toolType: type, draft: null, selectedAnnotationId: null });
    },

    addDraftPoint(pixel) {
      const s = get();
      const tool = resolveAnnotationTools(s.capabilities).find((t) => t.type === s.toolType);
      const frameId = currentFrameId(s);
      if (!tool || frameId == null) return;
      if (s.draft?.stage === 'details') return; // waiting for the form; ignore stray clicks
      const pixels = [...(s.draft?.pixels ?? []), [pixel[0], pixel[1]] as Pixel];
      set({
        draft: {
          type: tool.type,
          frameId,
          frameIndex: s.selectedFrameIndex,
          pixels,
          stage: pixels.length >= tool.pixelCount ? 'details' : 'placing',
        },
        selectedAnnotationId: null,
      });
    },

    removeLastDraftPoint() {
      const draft = get().draft;
      if (!draft) return;
      const pixels = draft.pixels.slice(0, -1);
      set({ draft: pixels.length === 0 ? null : { ...draft, pixels, stage: 'placing' } });
    },

    cancelDraft() {
      set({ draft: null });
    },

    escape() {
      const s = get();
      if (s.draft) set({ draft: null });
      else if (s.toolType) set({ toolType: null });
      else if (s.selectedAnnotationId) set({ selectedAnnotationId: null });
    },

    async commitAnnotation(details) {
      const s = get();
      const draft = s.draft;
      const tool = resolveAnnotationTools(s.capabilities).find((t) => t.type === draft?.type);
      if (!draft || !tool || draft.stage !== 'details') return failed('Nothing to save');
      if (s.committing) return failed('Still saving');
      const request = buildAnnotationRequest(draft, tool, details, s.objects);
      if (!request.ok) return request;
      set({ committing: true });
      try {
        const annotation = await api.addAnnotation(request.objectId, request.body);
        set((now) => ({
          draft: null,
          lastObjectId: request.objectId,
          selectedAnnotationId: annotation.annotation_id,
          annotations: now.currentFileId === annotation.file_id ? [...now.annotations, annotation] : now.annotations,
        }));
      } catch (error) {
        if (error instanceof UnauthorizedError) set({ authRequired: true });
        return failed(messageOf(error));
      } finally {
        set({ committing: false });
      }
      await reloadAfterMutation();
      return OK;
    },

    async deleteAnnotation(annotationId) {
      const done = await attempt('Deleting the annotation', async () => {
        await api.deleteAnnotation(annotationId);
        return true;
      });
      if (!done) return;
      set((s) => ({
        annotations: s.annotations.filter((a) => a.annotation_id !== annotationId),
        selectedAnnotationId: s.selectedAnnotationId === annotationId ? null : s.selectedAnnotationId,
      }));
      await reloadAfterMutation();
    },

    async deleteObject(objectId) {
      const done = await attempt('Deleting the object', async () => {
        await api.deleteObject(objectId);
        return true;
      });
      if (!done) return;
      set((s) => ({ lastObjectId: s.lastObjectId === objectId ? null : s.lastObjectId }));
      await reloadAfterMutation();
    },

    async addCameraObservation(form) {
      const frameId = currentFrameId(get());
      if (frameId == null) return failed('Select a frame first');
      const built = buildCameraObservation(form);
      if (!built.ok) return built;
      try {
        await api.addCameraObservation(frameId, built.value);
      } catch (error) {
        if (error instanceof UnauthorizedError) set({ authRequired: true });
        return failed(messageOf(error));
      }
      await reloadAfterMutation();
      return OK;
    },

    async deleteCameraObservation(observationId) {
      const done = await attempt('Deleting the observation', async () => {
        await api.deleteCameraObservation(observationId);
        return true;
      });
      if (done) await reloadAfterMutation();
    },

    async addScaleObservation(form) {
      const built = buildScaleObservation(form);
      if (!built.ok) return built;
      try {
        await api.addScaleObservation(built.value);
      } catch (error) {
        if (error instanceof UnauthorizedError) set({ authRequired: true });
        return failed(messageOf(error));
      }
      await reloadAfterMutation();
      return OK;
    },

    async deleteScaleObservation(observationId) {
      const done = await attempt('Deleting the observation', async () => {
        await api.deleteScaleObservation(observationId);
        return true;
      });
      if (done) await reloadAfterMutation();
    },

    async requestSolve() {
      const s = get();
      const video = currentVideo(s);
      if (!video || isSolveRunning(s)) return;
      const solve = await attempt('Starting the solve', () => api.startSolve([video.file_id]));
      if (!solve) return;
      set({ solve });
      if (solve.status === 'done' || solve.status === 'failed') await onSolveUpdate(solve);
      else watchSolve(solve.solve_id);
    },

    exportUrl(format) {
      const video = currentVideo(get());
      return video ? api.posesUrl(video.file_id, format) : null;
    },

    thumbnailUrl(frameIndex) {
      const id = get().frameIds[frameIndex];
      return id === undefined ? null : api.thumbnailUrl(id);
    },

    frameUrl(frameIndex) {
      const id = get().frameIds[frameIndex];
      return id === undefined ? null : api.frameUrl(id);
    },

    setView(patch) {
      set((s) => ({ view: { ...s.view, ...patch } }));
    },

    requestFit(target) {
      set((s) => (target === 'frame' ? { fitFrameRequest: s.fitFrameRequest + 1 } : { fit3dRequest: s.fit3dRequest + 1 }));
    },

    notify,

    dismissNotice(id) {
      set((s) => ({ notices: s.notices.filter((n) => n.id !== id) }));
    },
  };

  return { store, actions };
}
