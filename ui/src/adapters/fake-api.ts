// In-memory ApiPort: backs the tests and the demo mode (no server needed). It simulates video
// processing (growing thumbnail stream, progress with ETA, trails after the cut stage) and a solve
// that returns the ground truth of a synthetic world together with honest per-annotation residuals.
import { getRegisteredAnnotationTool } from '../core/annotation-tools';
import { ApiError, UnauthorizedError, type ApiPort, type StreamHandlers, type Unsubscribe, type UploadOptions } from '../core/api-port';
import type {
  Annotation, AnnotationCreate, AnnotationFilter, AnnotationTypeCapability, CameraObservation, CameraObservationIn, Capabilities, Feature, FrameInfo, Geometry, Health, ObjectInfo, Pixel, PoseExportFormat, Progress, ProgressStage, Residual, ScaleObservation, ScaleObservationIn, Solve, ThumbnailEvent, Trail, Video, VideoCreate, VideoSolution,
} from '../core/api-types';
import { createCameraModel } from '../core/camera-models';
import {
  add, cameraAngles, distance, normalize, poseApply, poseCompose, poseInverse, quatRotate, scale, sub,
  type Sim3, type Vec3,
} from '../core/math';
import { isValidId } from '../core/units';
import { distanceToPolylines } from '../core/viewport';
import { renderFrameSvg, svgDataUrl, truthPolylines } from './fake/render';
import { demoObjects, orbitSpec, uploadSpec, walkSpec, type FakeObject, type FakeVideoSpec } from './fake/world';

export interface FakeApiOptions {
  /** Start with the demo videos, objects and a few annotations (default true). */
  seedDemo?: boolean;
  /** Artificial latency of every call in ms (default 0). */
  latencyMs?: number;
  /** Simulation tick in ms (default 100). */
  tickMs?: number;
  /** Speed-up factor of the simulated video processing (default 1 ≈ 13 s for an upload). */
  processingSpeed?: number;
  /** Simulated duration of a solve in ms (default 1800). */
  solveDurationMs?: number;
  /** When set, calls fail with 401 until this token is supplied. */
  requireToken?: string | null;
  /** Extra annotation types to announce in GET /capabilities (extensibility tests). */
  extraAnnotationTypes?: AnnotationTypeCapability[];
  /** Number of frames of an uploaded video (default 150). */
  uploadFrameCount?: number;
}

interface Stage {
  stage: ProgressStage;
  duration: number;
}

interface FakeVideo {
  spec: FakeVideoSpec;
  video: Video;
  /** Simulated processing time so far; null when not processing. */
  elapsedMs: number | null;
  stages: Stage[];
  trailsCut: boolean;
  solution: VideoSolution | null;
}

interface Stream {
  tick(): void;
  closed: boolean;
}

/** Wording of the engine (engine/src/solve/gauge.cpp). */
export const SCALE_NOTE = 'scale is arbitrary: fixing it needs a scale observation, features of known size or two camera positions';
const SOLVE_STAGES = ['init', 'local', 'align', 'global', 'report'];
const frameIdOf = (fileId: string, index: number) => `${fileId}:${index}`;

export class FakeApi implements ApiPort {
  private readonly options: Required<Omit<FakeApiOptions, 'requireToken' | 'extraAnnotationTypes'>> &
    Pick<FakeApiOptions, 'requireToken' | 'extraAnnotationTypes'>;
  private token: string | null = null;
  private readonly videos = new Map<string, FakeVideo>();
  private readonly objects = new Map<string, FakeObject>();
  /** Geometry the fake "estimates" for free features, keyed by object/feature. */
  private readonly estimatedGeometry = new Map<string, Geometry>();
  private annotations: Annotation[] = [];
  private cameraObservations: CameraObservation[] = [];
  private scaleObservations: ScaleObservation[] = [];
  private readonly solves = new Map<string, { solve: Solve; elapsedMs: number }>();
  private readonly streams = new Set<Stream>();
  private timer: ReturnType<typeof setInterval> | null = null;
  private counter = 0;
  private readonly imageCache = new Map<string, string>();

  constructor(options: FakeApiOptions = {}) {
    this.options = {
      seedDemo: options.seedDemo ?? true,
      latencyMs: options.latencyMs ?? 0,
      tickMs: options.tickMs ?? 100,
      processingSpeed: options.processingSpeed ?? 1,
      solveDurationMs: options.solveDurationMs ?? 1800,
      uploadFrameCount: options.uploadFrameCount ?? 150,
      requireToken: options.requireToken ?? null,
      extraAnnotationTypes: options.extraAnnotationTypes,
    };
    if (this.options.seedDemo) this.seed();
  }

  // ---------------------------------------------------------------- setup

  private seed(): void {
    for (const object of demoObjects()) this.objects.set(object.object_id, object);
    const walk = this.addReadyVideo(walkSpec());
    this.addReadyVideo(orbitSpec());

    const sighting = (objectId: string, featureId: string, index: number, pixelsOf: (lines: Pixel[][]) => Pixel[] | null) => {
      const object = this.objects.get(objectId);
      const feature = object?.features.find((f) => f.feature_id === featureId);
      if (!object || !feature?.geometry) return;
      const lines = truthPolylines(walk.spec, index, object.T_world_object, feature.annotation_type, feature.geometry);
      const pixels = pixelsOf(lines);
      if (!pixels) return;
      this.annotations.push({
        annotation_id: this.nextId('a'),
        object_id: objectId,
        feature_id: featureId,
        annotation_type: feature.annotation_type,
        frame_id: frameIdOf(walk.spec.fileId, index),
        file_id: walk.spec.fileId,
        pixels,
        sigma_px: 2,
      });
    };
    const point = (dx = 0, dy = 0) => (lines: Pixel[][]): Pixel[] | null => {
      const p = lines[0]?.[0];
      return p ? [[p[0] + dx, p[1] + dy]] : null;
    };
    /** Two clicks on the longest visible piece, at the given fractions of its length. */
    const along = (from: number, to: number) => (lines: Pixel[][]): Pixel[] | null => {
      const line = [...lines].sort((a, b) => b.length - a.length)[0];
      if (!line || line.length < 2) return null;
      const at = (s: number) => line[Math.round(s * (line.length - 1))] as Pixel;
      return [at(from), at(to)];
    };
    sighting('survey-marker', 'sm-base', 40, point());
    sighting('survey-marker', 'sm-top', 40, point());
    sighting('survey-marker', 'sm-base', 180, point());
    // A sloppy click: after a solve this one stands out with a large residual.
    sighting('survey-marker', 'sm-top', 180, point(38, 24));
    sighting('survey-marker', 'sm-top', 300, point());
    sighting('lamp-post', 'lp-shaft', 120, along(0.47, 0.6));
    sighting('lamp-post', 'lp-shaft', 250, along(0.47, 0.6));
    sighting('shed', 'shed-corner', 90, along(0.5, 0.62));
    sighting('shed', 'shed-door', 90, point());

    this.cameraObservations.push({
      observation_id: this.nextId('c'),
      frame_id: frameIdOf(walk.spec.fileId, 0),
      file_id: walk.spec.fileId,
      position: { value: walk.spec.pose(0).t, accuracy: 0.05 },
    });
  }

  private addReadyVideo(spec: FakeVideoSpec): FakeVideo {
    const entry: FakeVideo = {
      spec,
      video: {
        file_id: spec.fileId,
        filename: spec.filename,
        camera_model_type: spec.cameraModelType,
        camera_model_params: spec.cameraModelParams,
        motion_type: spec.motionType,
        velocity: spec.velocity,
        status: 'ready',
        error: null,
        width: spec.width,
        height: spec.height,
        fps: spec.fps,
        frame_count: spec.frameCount,
        frames_available: spec.frameCount,
        revision: 1,
        solution_revision: null,
      },
      elapsedMs: null,
      stages: [],
      trailsCut: true,
      solution: null,
    };
    this.videos.set(spec.fileId, entry);
    return entry;
  }

  private nextId(prefix: string): string {
    this.counter += 1;
    return `${prefix}${this.counter}`;
  }

  // ---------------------------------------------------------------- plumbing

  private async call<T>(fn: () => T): Promise<T> {
    if (this.options.latencyMs > 0) await new Promise((resolve) => setTimeout(resolve, this.options.latencyMs));
    else await Promise.resolve();
    if (this.options.requireToken && this.token !== this.options.requireToken) throw new UnauthorizedError();
    return fn();
  }

  private need(fileId: string): FakeVideo {
    const entry = this.videos.get(fileId);
    if (!entry) throw new ApiError(`Video ${fileId} not found`, 404);
    return entry;
  }

  private locateFrame(frameId: string): { entry: FakeVideo; index: number } {
    const cut = frameId.lastIndexOf(':');
    const entry = this.videos.get(frameId.slice(0, cut));
    const index = Number(frameId.slice(cut + 1));
    if (!entry || !Number.isInteger(index) || index < 0 || index >= entry.spec.frameCount) {
      throw new ApiError(`Frame ${frameId} not found`, 404);
    }
    return { entry, index };
  }

  private bump(fileId?: string): void {
    for (const entry of this.videos.values()) if (!fileId || entry.spec.fileId === fileId) entry.video.revision += 1;
  }

  private ensureTimer(): void {
    if (this.timer) return;
    this.timer = setInterval(() => this.tick(), this.options.tickMs);
  }

  private tick(): void {
    let active = false;
    for (const entry of this.videos.values()) {
      if (entry.elapsedMs == null) continue;
      active = true;
      entry.elapsedMs += this.options.tickMs * this.options.processingSpeed;
      this.advance(entry);
    }
    for (const run of this.solves.values()) {
      if (run.solve.status === 'done' || run.solve.status === 'failed') continue;
      active = true;
      run.elapsedMs += this.options.tickMs;
      this.advanceSolve(run);
    }
    for (const stream of [...this.streams]) stream.tick();
    if (!active && this.streams.size === 0 && this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  /** Stop all simulation timers (tests). */
  dispose(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
    this.streams.clear();
  }

  private openStream(tick: () => boolean): Unsubscribe {
    const stream: Stream = {
      closed: false,
      tick: () => {
        if (stream.closed) return;
        if (tick()) close();
      },
    };
    const close = () => {
      stream.closed = true;
      this.streams.delete(stream);
    };
    this.streams.add(stream);
    this.ensureTimer();
    // First delivery right away, but never synchronously inside subscribe().
    void Promise.resolve().then(() => stream.tick());
    return close;
  }

  // ---------------------------------------------------------------- processing simulation

  private progressOf(entry: FakeVideo): Progress {
    if (entry.elapsedMs == null) {
      const failed = entry.video.status === 'failed';
      return { stage: failed ? 'failed' : entry.video.status === 'ready' ? 'done' : 'queued', fraction: failed ? 0 : entry.video.status === 'ready' ? 1 : 0, eta_seconds: null, message: '' };
    }
    const total = entry.stages.reduce((sum, s) => sum + s.duration, 0);
    let start = 0;
    let current = entry.stages[0] as Stage;
    for (const stage of entry.stages) {
      current = stage;
      if (entry.elapsedMs < start + stage.duration) break;
      start += stage.duration;
    }
    const messages: Partial<Record<ProgressStage, string>> = {
      queued: 'Waiting for the worker',
      probe: 'Reading video properties',
      decode: `Decoding frames (${entry.video.frames_available}/${entry.spec.frameCount})`,
      track: 'Tracking features',
      cut: 'Cutting trails',
      init: 'Initialising trail poses',
    };
    return {
      stage: current.stage,
      fraction: Math.min(1, entry.elapsedMs / total),
      eta_seconds: Math.max(0, (total - entry.elapsedMs) / 1000 / this.options.processingSpeed),
      message: messages[current.stage] ?? '',
    };
  }

  private advance(entry: FakeVideo): void {
    if (entry.elapsedMs == null) return;
    const { spec, video } = entry;
    const total = entry.stages.reduce((sum, s) => sum + s.duration, 0);
    const startOf = (name: ProgressStage) => {
      let start = 0;
      for (const stage of entry.stages) {
        if (stage.stage === name) return start;
        start += stage.duration;
      }
      return total;
    };
    const decodeStart = startOf('decode');
    const decodeDuration = entry.stages.find((s) => s.stage === 'decode')?.duration ?? 1;
    if (entry.elapsedMs >= decodeStart && video.width == null) {
      video.width = spec.width;
      video.height = spec.height;
      video.fps = spec.fps;
      video.frame_count = spec.frameCount;
    }
    video.frames_available = Math.max(0, Math.min(spec.frameCount, Math.floor(((entry.elapsedMs - decodeStart) / decodeDuration) * spec.frameCount)));
    if (entry.elapsedMs >= startOf('init')) entry.trailsCut = true;
    if (entry.elapsedMs >= total) {
      video.frames_available = spec.frameCount;
      video.status = 'ready';
      entry.trailsCut = true;
      entry.elapsedMs = null;
    }
  }

  // ---------------------------------------------------------------- geometry helpers

  private trailsOf(entry: FakeVideo): Trail[] {
    if (!entry.trailsCut) return [];
    const { spec } = entry;
    return spec.trailStarts.map((start, i) => {
      const end = (spec.trailStarts[i + 1] ?? spec.frameCount) - 1;
      return { trail_id: `${spec.fileId}-t${i}`, start_index: start, end_index: end, frame_count: end - start + 1 };
    });
  }

  private trailIdAt(entry: FakeVideo, index: number): string | null {
    return this.trailsOf(entry).find((t) => index >= t.start_index && index <= t.end_index)?.trail_id ?? null;
  }

  /** S_world_trail of the ground truth: trail frame = central camera, unit baseline to the next frame. */
  private trailSim(entry: FakeVideo, trail: Trail): Sim3 {
    const central = Math.floor((trail.start_index + trail.end_index) / 2);
    const T = entry.spec.pose(central);
    const next = Math.min(trail.end_index, central + 1);
    const baseline = next === central ? 1 : distance(T.t, entry.spec.pose(next).t) || 1;
    return { t: T.t, q: T.q, s: baseline };
  }

  private initialSolution(entry: FakeVideo): VideoSolution {
    const trails = this.trailsOf(entry);
    const frames: VideoSolution['frames'] = [];
    if (entry.video.status === 'ready') {
      for (const trail of trails) {
        const S = this.trailSim(entry, trail);
        const inverse = poseInverse({ t: S.t, q: S.q });
        for (let index = trail.start_index; index <= trail.end_index; index++) {
          const local = poseCompose(inverse, entry.spec.pose(index));
          frames.push({
            frame_id: frameIdOf(entry.spec.fileId, index),
            index,
            trail_id: trail.trail_id,
            T_world_frame: { q: local.q, t: scale(local.t, 1 / S.s) },
          });
        }
      }
    }
    return {
      file_id: entry.spec.fileId,
      solve_id: null,
      revision: null,
      stale: false,
      frames,
      trails: trails.map((t) => ({ trail_id: t.trail_id, S_world_trail: { t: [0, 0, 0], q: [1, 0, 0, 0], s: 1 } })),
      objects: [],
      features: [],
      residuals: [],
      gauge_notes: [],
    };
  }

  private geometryOf(feature: Feature): Geometry | null {
    return feature.geometry ?? this.estimatedGeometry.get(`${feature.object_id}/${feature.feature_id}`) ?? null;
  }

  /** Give a new object a world pose and a free feature a geometry, consistent with its first sighting. */
  private settle(object: FakeObject, feature: Feature, entry: FakeVideo, index: number, pixels: Pixel[], isNewObject: boolean): void {
    const { spec } = entry;
    const model = createCameraModel(spec.cameraModelType, spec.cameraModelParams, spec.width, spec.height);
    if (!model) return;
    const camera = spec.pose(index);
    const hit = (pixel: Pixel, range?: number): { point: Vec3; range: number } => {
      const direction = quatRotate(camera.q, model.unproject(pixel));
      const t = range ?? (direction[2] < -0.03 ? Math.min(60, -camera.t[2] / direction[2]) : 8);
      return { point: add(camera.t, scale(direction, t)), range: t };
    };
    const first = hit(pixels[0] ?? [spec.width / 2, spec.height / 2]);
    if (isNewObject) {
      const g = feature.geometry;
      const anchor = (g && [g.offset, g.point, g.origin].find((v): v is number[] => Array.isArray(v) && v.length === 3)) || [0, 0, 0];
      object.T_world_object = { t: sub(first.point, anchor as Vec3), q: [1, 0, 0, 0] };
    }
    if (feature.geometry) return;
    const toObject = (p: Vec3) => poseApply(poseInverse(object.T_world_object), p);
    const local = toObject(first.point);
    const second = pixels[1] ? toObject(hit(pixels[1], first.range).point) : null;
    const direction = second ? normalize(sub(second, local)) : ([0, 0, 1] as Vec3);
    let geometry: Geometry | null = null;
    if (feature.annotation_type === 'point_feature') geometry = { offset: local };
    else if (feature.annotation_type === 'edge_line') geometry = { point: local, direction };
    else if (feature.annotation_type === 'cylinder_silhouette') geometry = { origin: local, axis: direction, radius: 0.05 };
    if (geometry) this.estimatedGeometry.set(`${feature.object_id}/${feature.feature_id}`, geometry);
  }

  private annotationChi2(annotation: Annotation): number | null {
    const { entry, index } = this.locateFrame(annotation.frame_id);
    const object = this.objects.get(annotation.object_id);
    const feature = object?.features.find((f) => f.feature_id === annotation.feature_id);
    const geometry = feature ? this.geometryOf(feature) : null;
    if (!object || !feature || !geometry) return null;
    const lines = truthPolylines(entry.spec, index, object.T_world_object, feature.annotation_type, geometry);
    if (lines.length === 0) return null;
    let chi2 = 0;
    for (const pixel of annotation.pixels) chi2 += (distanceToPolylines(pixel, lines) / annotation.sigma_px) ** 2;
    return chi2;
  }

  private buildSolution(entry: FakeVideo, solveId: string): VideoSolution {
    const { spec } = entry;
    const trails = this.trailsOf(entry);
    const frames: VideoSolution['frames'] = [];
    for (const trail of trails) {
      for (let index = trail.start_index; index <= trail.end_index; index++) {
        frames.push({ frame_id: frameIdOf(spec.fileId, index), index, trail_id: trail.trail_id, T_world_frame: spec.pose(index) });
      }
    }
    const annotations = this.annotations.filter((a) => a.file_id === spec.fileId);
    const observations = this.cameraObservations.filter((o) => o.file_id === spec.fileId);
    const objectIds = new Set(annotations.map((a) => a.object_id));
    const residuals: Residual[] = [];
    for (const annotation of annotations) {
      const chi2 = this.annotationChi2(annotation);
      if (chi2 != null) residuals.push({ ref_id: annotation.annotation_id, kind: 'annotation', type: annotation.annotation_type, chi2 });
    }
    const wrap = (angle: number) => Math.atan2(Math.sin(angle), Math.cos(angle));
    for (const observation of observations) {
      const pose = spec.pose(this.locateFrame(observation.frame_id).index);
      const angles = cameraAngles(pose.q);
      if (observation.position) {
        residuals.push({ ref_id: observation.observation_id, kind: 'camera_observation', type: 'camera_position', chi2: (distance(observation.position.value, pose.t) / observation.position.accuracy) ** 2 });
      }
      if (observation.tilt) {
        const chi2 = ((observation.tilt.pitch - angles.pitch) / observation.tilt.accuracy) ** 2 + (wrap(observation.tilt.roll - angles.roll) / observation.tilt.accuracy) ** 2;
        residuals.push({ ref_id: observation.observation_id, kind: 'camera_observation', type: 'camera_tilt', chi2 });
      }
      if (observation.yaw) {
        residuals.push({ ref_id: observation.observation_id, kind: 'camera_observation', type: 'camera_yaw', chi2: (wrap(observation.yaw.value - angles.yaw) / observation.yaw.accuracy) ** 2 });
      }
    }
    for (const observation of this.scaleObservations) {
      const a = this.objects.get(observation.object_a_id);
      const b = this.objects.get(observation.object_b_id);
      if (!a || !b || !(objectIds.has(a.object_id) || objectIds.has(b.object_id))) continue;
      const d = distance(poseApply(a.T_world_object, observation.object_a_offset), poseApply(b.T_world_object, observation.object_b_offset));
      residuals.push({ ref_id: observation.observation_id, kind: 'scale_observation', type: 'scale_distance', chi2: ((d - observation.distance_a_b) / (observation.accuracy ?? 0.01)) ** 2 });
    }
    const objects = [...this.objects.values()].filter((o) => objectIds.has(o.object_id));
    const gauge: string[] = [];
    const positions = observations.filter((o) => o.position).length;
    if (this.scaleObservations.length === 0 && positions < 2) gauge.push(SCALE_NOTE);
    if (positions === 0) gauge.push('position is arbitrary: no position observation');
    if (positions < 2 && !observations.some((o) => o.yaw)) gauge.push('yaw (heading) is arbitrary: fixing it needs a yaw observation or two camera positions that differ horizontally');
    return {
      file_id: spec.fileId,
      solve_id: solveId,
      revision: entry.video.revision,
      stale: false,
      frames,
      trails: trails.map((t) => ({ trail_id: t.trail_id, S_world_trail: this.trailSim(entry, t) })),
      objects: objects.map((o) => ({ object_id: o.object_id, T_world_object: o.T_world_object })),
      features: objects.flatMap((o) =>
        o.features.flatMap((f) => {
          const geometry = this.geometryOf(f);
          return geometry ? [{ feature_id: f.feature_id, object_id: o.object_id, annotation_type: f.annotation_type, geometry }] : [];
        }),
      ),
      residuals,
      gauge_notes: gauge,
    };
  }

  private advanceSolve(run: { solve: Solve; elapsedMs: number }): void {
    const fraction = Math.min(1, run.elapsedMs / Math.max(1, this.options.solveDurationMs));
    const stage = SOLVE_STAGES[Math.min(SOLVE_STAGES.length - 1, Math.floor(fraction * SOLVE_STAGES.length))] ?? 'report';
    if (fraction < 1) {
      run.solve = { ...run.solve, status: 'running', stage, fraction };
      return;
    }
    let chi2 = 0;
    for (const fileId of run.solve.file_ids) {
      const entry = this.videos.get(fileId);
      if (!entry || entry.video.status !== 'ready') continue;
      entry.solution = this.buildSolution(entry, run.solve.solve_id);
      entry.video.solution_revision = entry.video.revision;
      chi2 += entry.solution.residuals.reduce((sum, r) => sum + r.chi2, 0);
    }
    run.solve = {
      ...run.solve,
      status: 'done',
      stage: 'report',
      fraction: 1,
      summary: { iterations: 12, initial_chi2: chi2 * 40 + 100, final_chi2: chi2, time_s: this.options.solveDurationMs / 1000, message: 'converged' },
    };
  }

  // ---------------------------------------------------------------- ApiPort

  setAuthToken(token: string | null): void {
    this.token = token;
  }

  getHealth(): Promise<Health> {
    return this.call(() => ({ status: 'ok', version: 'fake-0.1.0', engine_version: 'fake', git_sha: null, engine_git_sha: null, ui_git_sha: null }));
  }

  getCapabilities(): Promise<Capabilities> {
    return this.call(() => ({
      version: 'fake-0.1.0',
      camera_models: [
        { type: 'equirect_360', params: [] },
        { type: 'pinhole', params: ['cx', 'cy', 'f'] },
      ],
      motion_types: ['stable_level', 'stable_yaw', 'handheld'],
      velocities: ['slow', 'fast', 'timelapse'],
      annotation_types: [
        { type: 'point_feature', pixel_count: 1, geometry_fields: ['offset'] },
        { type: 'edge_line', pixel_count: 2, geometry_fields: ['point', 'direction'] },
        { type: 'cylinder_silhouette', pixel_count: 2, geometry_fields: ['origin', 'axis', 'radius'] },
        ...(this.options.extraAnnotationTypes ?? []),
      ],
      observation_types: ['camera', 'scale'],
      engine: { version: 'fake', format_version: 1 },
    }));
  }

  listVideos(): Promise<Video[]> {
    return this.call(() => [...this.videos.values()].map((e) => ({ ...e.video })));
  }

  getVideo(fileId: string): Promise<Video> {
    return this.call(() => ({ ...this.need(fileId).video }));
  }

  createVideo(input: VideoCreate): Promise<Video> {
    return this.call(() => {
      if (!isValidId(input.file_id)) throw new ApiError('Invalid file_id', 422);
      if (this.videos.has(input.file_id)) throw new ApiError(`Video ${input.file_id} already exists`, 409);
      const spec = uploadSpec(
        input.file_id, input.file_id, input.camera_model_type, input.camera_model_params, input.motion_type, input.velocity,
        this.options.uploadFrameCount,
      );
      const entry: FakeVideo = {
        spec,
        video: {
          ...input,
          camera_model_params: spec.cameraModelParams,
          filename: null,
          status: 'created',
          error: null,
          width: null,
          height: null,
          fps: null,
          frame_count: null,
          frames_available: 0,
          revision: 0,
          solution_revision: null,
        },
        elapsedMs: null,
        stages: [],
        trailsCut: false,
        solution: null,
      };
      this.videos.set(input.file_id, entry);
      return { ...entry.video };
    });
  }

  uploadVideoContent(fileId: string, _content: Blob, options: UploadOptions = {}): Promise<Video> {
    return this.call(() => {
      const entry = this.need(fileId);
      options.onProgress?.(1);
      const n = entry.spec.frameCount;
      entry.video.filename = options.filename ?? `${fileId}.mp4`;
      entry.video.status = 'processing';
      entry.stages = [
        { stage: 'queued', duration: 400 },
        { stage: 'probe', duration: 400 },
        { stage: 'decode', duration: n * 40 },
        { stage: 'track', duration: n * 30 },
        { stage: 'cut', duration: 400 },
        { stage: 'init', duration: 800 },
      ];
      entry.elapsedMs = 0;
      this.ensureTimer();
      return { ...entry.video };
    });
  }

  deleteVideo(fileId: string): Promise<void> {
    return this.call(() => {
      this.need(fileId);
      this.videos.delete(fileId);
      this.annotations = this.annotations.filter((a) => a.file_id !== fileId);
      this.cameraObservations = this.cameraObservations.filter((o) => o.file_id !== fileId);
    });
  }

  subscribeProgress(fileId: string, handlers: StreamHandlers<Progress>): Unsubscribe {
    let last = '';
    return this.openStream(() => {
      const entry = this.videos.get(fileId);
      if (!entry) {
        handlers.onError?.(new ApiError(`Video ${fileId} not found`, 404));
        return true;
      }
      const progress = this.progressOf(entry);
      const key = `${progress.stage}|${Math.round(progress.fraction * 100)}`;
      if (key !== last) handlers.onEvent(progress);
      last = key;
      if (progress.stage === 'done' || progress.stage === 'failed') {
        handlers.onEnd?.();
        return true;
      }
      return false;
    });
  }

  subscribeThumbnails(fileId: string, handlers: StreamHandlers<ThumbnailEvent>): Unsubscribe {
    let sent = 0;
    return this.openStream(() => {
      const entry = this.videos.get(fileId);
      if (!entry) {
        handlers.onError?.(new ApiError(`Video ${fileId} not found`, 404));
        return true;
      }
      for (; sent < entry.video.frames_available; sent++) {
        const frame_id = frameIdOf(fileId, sent);
        handlers.onEvent({ frame_id, index: sent, url: `/api/v1/thumbnails/${frame_id}` });
      }
      if (entry.video.status === 'ready' || entry.video.status === 'failed') {
        handlers.onEnd?.();
        return true;
      }
      return false;
    });
  }

  listFrames(fileId: string): Promise<FrameInfo[]> {
    return this.call(() => {
      const entry = this.need(fileId);
      return Array.from({ length: entry.video.frames_available }, (_, index) => ({
        frame_id: frameIdOf(fileId, index),
        index,
        timestamp: index / entry.spec.fps,
        trail_id: this.trailIdAt(entry, index),
      }));
    });
  }

  listTrails(fileId: string): Promise<Trail[]> {
    return this.call(() => this.trailsOf(this.need(fileId)));
  }

  getSolution(fileId: string): Promise<VideoSolution> {
    return this.call(() => {
      const entry = this.need(fileId);
      if (!entry.solution) return this.initialSolution(entry);
      return { ...entry.solution, stale: entry.solution.revision !== entry.video.revision };
    });
  }

  private image(frameId: string, kind: 'thumb' | 'full'): string {
    const key = `${kind}|${frameId}`;
    const cached = this.imageCache.get(key);
    if (cached) return cached;
    let url: string;
    try {
      const { entry, index } = this.locateFrame(frameId);
      const { width, height } = entry.spec;
      const thumbWidth = 480;
      const size = kind === 'thumb' ? { width: thumbWidth, height: Math.round((thumbWidth * height) / width) } : { width, height };
      url = svgDataUrl(renderFrameSvg(entry.spec, [...this.objects.values()], index, { ...size, detail: kind }));
    } catch {
      url = svgDataUrl('<svg xmlns="http://www.w3.org/2000/svg" width="16" height="8"/>');
    }
    const limit = kind === 'thumb' ? 600 : 12;
    const kindKeys = [...this.imageCache.keys()].filter((k) => k.startsWith(kind));
    if (kindKeys.length >= limit && kindKeys[0] !== undefined) this.imageCache.delete(kindKeys[0]);
    this.imageCache.set(key, url);
    return url;
  }

  thumbnailUrl(frameId: string): string {
    return this.image(frameId, 'thumb');
  }

  frameUrl(frameId: string): string {
    return this.image(frameId, 'full');
  }

  posesUrl(fileId: string, format: PoseExportFormat): string {
    const entry = this.videos.get(fileId);
    const solution = entry ? (entry.solution ?? this.initialSolution(entry)) : null;
    const poses = (solution?.frames ?? []).map((f) => ({ frame_id: f.frame_id, index: f.index, timestamp: f.index / (entry?.spec.fps ?? 30), T_world_frame: f.T_world_frame }));
    const json = JSON.stringify({ file_id: fileId, solve_id: solution?.solve_id ?? null, frames: poses });
    if (format === 'json') return `data:application/json;charset=utf-8,${encodeURIComponent(json)}`;
    const script = `# Pandora ToolBox demo export for Blender\nimport json\nPOSES = json.loads(r'''${json}''')\nprint(len(POSES["frames"]), "camera poses")\n`;
    return `data:text/x-python;charset=utf-8,${encodeURIComponent(script)}`;
  }

  listObjects(): Promise<ObjectInfo[]> {
    return this.call(() => [...this.objects.values()].map((o) => ({ object_id: o.object_id, features: o.features.map((f) => ({ ...f })) })));
  }

  deleteObject(objectId: string): Promise<void> {
    return this.call(() => {
      if (!this.objects.delete(objectId)) throw new ApiError(`Object ${objectId} not found`, 404);
      this.annotations = this.annotations.filter((a) => a.object_id !== objectId);
      this.scaleObservations = this.scaleObservations.filter((o) => o.object_a_id !== objectId && o.object_b_id !== objectId);
      this.bump();
    });
  }

  addAnnotation(objectId: string, body: AnnotationCreate): Promise<Annotation> {
    return this.call(() => {
      const params = body.annotation_params;
      if (!isValidId(objectId)) throw new ApiError('Invalid object_id', 422);
      const { entry, index } = this.locateFrame(params.frame_id);
      const tool = getRegisteredAnnotationTool(body.annotation_type);
      const expected = tool?.pixelCount ?? this.options.extraAnnotationTypes?.find((t) => t.type === body.annotation_type)?.pixel_count;
      if (expected === undefined) throw new ApiError(`Unknown annotation_type ${body.annotation_type}`, 422);
      if (params.pixels.length !== expected) throw new ApiError(`${body.annotation_type} needs ${expected} pixel(s)`, 422);

      let object = this.objects.get(objectId);
      const isNewObject = !object;
      if (!object) object = { object_id: objectId, T_world_object: { t: [0, 0, 0], q: [1, 0, 0, 0] }, features: [] };
      let feature = params.feature_id ? object.features.find((f) => f.feature_id === params.feature_id) : undefined;
      if (feature && feature.annotation_type !== body.annotation_type) {
        throw new ApiError(`Feature ${feature.feature_id} is a ${feature.annotation_type}`, 422);
      }
      if (!feature) {
        if (params.feature_id !== undefined && !isValidId(params.feature_id)) throw new ApiError('Invalid feature_id', 422);
        if (!params.free && !params.geometry) throw new ApiError('geometry is required for a new feature that is not free', 422);
        feature = {
          feature_id: params.feature_id ?? this.nextId('f'),
          object_id: objectId,
          annotation_type: body.annotation_type,
          geometry: params.free ? null : (params.geometry ?? null),
          free: params.free ?? false,
        };
        object.features.push(feature);
        this.settle(object, feature, entry, index, params.pixels, isNewObject);
      }
      this.objects.set(objectId, object);
      const annotation: Annotation = {
        annotation_id: this.nextId('a'),
        object_id: objectId,
        feature_id: feature.feature_id,
        annotation_type: body.annotation_type,
        frame_id: params.frame_id,
        file_id: entry.spec.fileId,
        pixels: params.pixels.map((p): Pixel => [p[0], p[1]]),
        sigma_px: params.sigma_px ?? 2,
      };
      this.annotations.push(annotation);
      if (isNewObject) this.bump();
      else this.bump(entry.spec.fileId);
      return { ...annotation };
    });
  }

  listAnnotations(filter: AnnotationFilter = {}): Promise<Annotation[]> {
    return this.call(() =>
      this.annotations
        .filter((a) => (!filter.file_id || a.file_id === filter.file_id) && (!filter.frame_id || a.frame_id === filter.frame_id) && (!filter.object_id || a.object_id === filter.object_id))
        .map((a) => ({ ...a })),
    );
  }

  deleteAnnotation(annotationId: string): Promise<void> {
    return this.call(() => {
      const annotation = this.annotations.find((a) => a.annotation_id === annotationId);
      if (!annotation) throw new ApiError(`Annotation ${annotationId} not found`, 404);
      this.annotations = this.annotations.filter((a) => a !== annotation);
      this.bump(annotation.file_id);
    });
  }

  addCameraObservation(frameId: string, body: CameraObservationIn): Promise<CameraObservation> {
    return this.call(() => {
      const { entry } = this.locateFrame(frameId);
      if (!body.position && !body.tilt && !body.yaw) throw new ApiError('At least one of position, tilt, yaw is required', 422);
      const observation: CameraObservation = { ...body, observation_id: this.nextId('c'), frame_id: frameId, file_id: entry.spec.fileId };
      this.cameraObservations.push(observation);
      this.bump(entry.spec.fileId);
      return { ...observation };
    });
  }

  listCameraObservations(fileId?: string): Promise<CameraObservation[]> {
    return this.call(() => this.cameraObservations.filter((o) => !fileId || o.file_id === fileId).map((o) => ({ ...o })));
  }

  deleteCameraObservation(observationId: string): Promise<void> {
    return this.call(() => {
      const observation = this.cameraObservations.find((o) => o.observation_id === observationId);
      if (!observation) throw new ApiError(`Observation ${observationId} not found`, 404);
      this.cameraObservations = this.cameraObservations.filter((o) => o !== observation);
      this.bump(observation.file_id);
    });
  }

  addScaleObservation(body: ScaleObservationIn): Promise<ScaleObservation> {
    return this.call(() => {
      if (!this.objects.has(body.object_a_id) || !this.objects.has(body.object_b_id)) throw new ApiError('Unknown object', 404);
      if (!(body.distance_a_b > 0)) throw new ApiError('distance_a_b must be positive', 422);
      const observation: ScaleObservation = { accuracy: 0.01, ...body, observation_id: this.nextId('s') };
      this.scaleObservations.push(observation);
      this.bump();
      return { ...observation };
    });
  }

  listScaleObservations(): Promise<ScaleObservation[]> {
    return this.call(() => this.scaleObservations.map((o) => ({ ...o })));
  }

  deleteScaleObservation(observationId: string): Promise<void> {
    return this.call(() => {
      const before = this.scaleObservations.length;
      this.scaleObservations = this.scaleObservations.filter((o) => o.observation_id !== observationId);
      if (this.scaleObservations.length === before) throw new ApiError(`Observation ${observationId} not found`, 404);
      this.bump();
    });
  }

  startSolve(fileIds?: string[]): Promise<Solve> {
    return this.call(() => {
      const ids = fileIds ?? [...this.videos.values()].filter((e) => e.video.status === 'ready').map((e) => e.spec.fileId);
      for (const id of ids) {
        if (this.need(id).video.status !== 'ready') throw new ApiError(`Video ${id} is not ready`, 409);
      }
      const solve: Solve = { solve_id: this.nextId('solve-'), status: 'queued', stage: 'queued', fraction: 0, file_ids: ids, error: null, summary: null };
      this.solves.set(solve.solve_id, { solve, elapsedMs: 0 });
      this.ensureTimer();
      return { ...solve };
    });
  }

  getSolve(solveId: string): Promise<Solve> {
    return this.call(() => {
      const run = this.solves.get(solveId);
      if (!run) throw new ApiError(`Solve ${solveId} not found`, 404);
      return { ...run.solve };
    });
  }

  subscribeSolve(solveId: string, handlers: StreamHandlers<Solve>): Unsubscribe {
    let last = '';
    return this.openStream(() => {
      const run = this.solves.get(solveId);
      if (!run) {
        handlers.onError?.(new ApiError(`Solve ${solveId} not found`, 404));
        return true;
      }
      const key = `${run.solve.status}|${run.solve.stage}|${Math.round(run.solve.fraction * 100)}`;
      if (key !== last) handlers.onEvent({ ...run.solve });
      last = key;
      if (run.solve.status === 'done' || run.solve.status === 'failed') {
        handlers.onEnd?.();
        return true;
      }
      return false;
    });
  }
}
